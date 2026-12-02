#!/usr/bin/env python3
"""Overlay the branch-built routing fix on the official macOS arm64 0.1.13 Beta."""
import argparse
import ctypes
import hashlib
import json
import os
from pathlib import Path
import platform
import plistlib
import shutil
import sqlite3
import struct
import subprocess
import sys
import tempfile
import time

BUNDLE_ID = "com.t3tools.t3code"
MODULES = {
    "runtimeLayer-bHa_wuNB.mjs": "b1f1d6ce44e1b16124753de7f37505fb8a9cbb315754f4b46ffce1c057825d5c",
    "server-B8LwMtOy.mjs": "aca92129c6b8b58c799aa0d619beb19f1537403da1d44f70625b45c1036a9d76",
}
APPKIT = '''ObjC.import("AppKit");
function run(args) {
  const apps = $.NSWorkspace.sharedWorkspace.runningApplications.js.filter(app =>
    ObjC.unwrap(app.bundleIdentifier) === args[1] && ObjC.unwrap(app.bundleURL.path) === args[0]);
  const pids = apps.map(app => Number(app.processIdentifier));
  if (args[2] === "quit") apps.forEach(app => {
    if (!app.terminate) throw new Error("The application declined a normal quit request.");
  });
  return JSON.stringify(pids);
}'''


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def run(*args):
    return subprocess.check_output([str(arg) for arg in args], stderr=subprocess.PIPE)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def once(data, old, new):
    require(data.count(old) == 1, "Unsupported module layout; expected one patch anchor.")
    return data.replace(old, new)


def block(data, start, end):
    require(data.count(start) == 1, "Unsupported build; expected one function anchor.")
    offset = data.index(start)
    return data[offset:data.index(end, offset)]


def built_module(dist, pattern, anchor):
    matches = [data for path in dist.glob(pattern) if anchor in (data := path.read_bytes())]
    require(len(matches) == 1, "Build apps/server/dist from this branch before installing.")
    return matches[0]


def packed(header):
    for entry in header["files"].values():
        if "files" in entry:
            yield from packed(entry)
        elif "offset" in entry:
            yield entry


def stage(app, candidate, dist):
    info = plistlib.loads((app / "Contents/Info.plist").read_bytes())
    require(info.get("CFBundleIdentifier") == BUNDLE_ID and
            info.get("CFBundleShortVersionString") == "0.1.13" and
            info.get("CFBundleDisplayName") == "T3 Code (Beta)",
            "This installer requires the official T3 Code (Beta) 0.1.13 arm64 app.")
    executable = app / "Contents/MacOS" / info["CFBundleExecutable"]
    require(run("/usr/bin/lipo", "-archs", executable).strip() == b"arm64", "Expected an arm64 app.")
    run("/usr/bin/codesign", "--verify", "--deep", "--strict",
        '-R=anchor apple generic and certificate leaf[subject.OU] = "ARK85ZXQ4Z"', app)
    with (app / "Contents/Resources/app.asar").open("rb") as source:
        _, pickle_size, _, json_size = struct.unpack("<4I", source.read(16))
        raw_header, data_start = source.read(json_size), 8 + pickle_size
        integrity = info["ElectronAsarIntegrity"]["Resources/app.asar"]
        require(integrity == {"algorithm": "SHA256", "hash": sha(raw_header)}, "ASAR header integrity mismatch.")
        header = json.loads(raw_header)
        modules = header["files"]["apps"]["files"]["server"]["files"]["dist"]["files"]
        originals = {}
        for name, expected in MODULES.items():
            entry = modules[name]
            source.seek(data_start + int(entry["offset"]))
            originals[name] = source.read(entry["size"])
            require(sha(originals[name]) == expected == entry["integrity"]["hash"],
                    "Unsupported or already modified official module: " + name)
        runtime_name, server_name = MODULES
        anchor = b"\t\tconst installed = !isCodexAppServerSpawnError(error);"
        end = b"\tif (isNone(probeResult.success))"
        runtime_built = built_module(dist, "runtimeLayer-*.mjs", b"const workspaceRoutingTimedOut =")
        old = block(originals[runtime_name], anchor, end)
        new = block(runtime_built, anchor, end)
        addition = b'\n\t\tconst workspaceRoutingTimedOut = error._tag === "CodexAppServerRequestError" && error.method === "account/read" && error.message === "workspace routing discovery timed out";'
        # Reject unrelated bundled changes or renamed imports in the copied probe block.
        require(once(once(new, addition, b""), b'status: workspaceRoutingTimedOut ? "warning" : "error"',
                     b'status: "error"') == old, "Built probe contains unsupported changes.")
        runtime = once(originals[runtime_name], old, new)
        start = b'\tconst resolveTargetRechecking = fn("OrchestratorMcpService.resolveTargetRechecking")'
        built = built_module(dist, "server-*.mjs", start)
        replacement = block(built, start, b"\tconst resolveTarget = ")
        require(sha(replacement) == "21fcdfabca9e3b236369551f324a7ab05903c6ceb331cd6a85e5aa92ada3aee4",
                "Built orchestration function differs from the supported fix; refusing unsafe import aliases.")
        server = once(originals[server_name], block(originals[server_name],
                      b"\tconst resolveTargetRechecking = (input) => {", b"\tconst resolveTarget = "), replacement)
        replacements = []
        for name, contents in ((runtime_name, runtime), (server_name, server)):
            entry = modules[name]
            replacements.append((int(entry["offset"]), entry["size"], contents))
            entry["size"] = len(contents)
            checks = entry["integrity"]
            checks["hash"] = sha(contents)
            checks["blocks"] = [sha(contents[i:i + checks["blockSize"]])
                                for i in range(0, len(contents), checks["blockSize"])]
        for entry in packed(header):
            offset = int(entry["offset"])
            entry["offset"] = str(offset + sum(len(data) - size for start, size, data in replacements if start < offset))
        raw_header = json.dumps(header, separators=(",", ":"), ensure_ascii=False).encode()
        payload = struct.pack("<I", len(raw_header)) + raw_header
        payload += b"\0" * (-len(payload) % 4)
        require(not candidate.exists() and not candidate.is_symlink(), "The staged app already exists; choose an empty destination.")
        run("/usr/bin/ditto", app, candidate)
        asar = candidate / "Contents/Resources/app.asar"
        with asar.open("wb") as target:
            target.write(struct.pack("<III", 4, 4 + len(payload), len(payload)) + payload)
            cursor = 0
            for offset, size, contents in sorted(replacements):
                source.seek(data_start + cursor)
                remaining = offset - cursor
                while remaining:
                    chunk = source.read(min(remaining, 1024 * 1024))
                    require(chunk, "Unexpected end of official ASAR.")
                    target.write(chunk)
                    remaining -= len(chunk)
                target.write(contents)
                cursor = offset + size
            source.seek(data_start + cursor)
            shutil.copyfileobj(source, target)
    integrity["hash"] = sha(raw_header)
    (candidate / "Contents/Info.plist").write_bytes(plistlib.dumps(info, sort_keys=False))
    entitlements = plistlib.loads(run("/usr/bin/codesign", "-d", "--entitlements", ":-", app))
    for key in ("com.apple.application-identifier", "com.apple.developer.associated-domains",
                "com.apple.developer.team-identifier", "keychain-access-groups"):
        entitlements.pop(key, None)
    with tempfile.TemporaryDirectory() as temporary:
        path = Path(temporary) / "entitlements.plist"
        path.write_bytes(plistlib.dumps(entitlements))
        run("/usr/bin/codesign", "--force", "--sign", "-", "--options", "runtime", "--entitlements", path, candidate)
    if b"com.apple.quarantine" in run("/usr/bin/xattr", candidate).splitlines():
        run("/usr/bin/xattr", "-d", "com.apple.quarantine", candidate)
    run("/usr/bin/codesign", "--verify", "--deep", "--strict", candidate)
    print("Staged and verified two routing fixes; official nested signatures and sidecars retained.", flush=True)


def idle_database():
    require(not os.environ.get("T3CODE_HOME"), "Normal installation supports the default T3 home only.")
    database = Path.home() / ".t3/userdata/statev2.sqlite"
    if not database.exists():
        return
    with sqlite3.connect(database.as_uri() + "?mode=ro", uri=True) as connection:
        connection.execute("PRAGMA query_only = ON")
        tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        for table, predicate in (
            ("workflow_runs", "ended_at IS NULL"),
            ("orchestration_v2_projection_runs", "completed_at IS NULL"),
        ):
            require(table in tables, "Cannot verify active work in the default database; installation stopped.")
            require(not connection.execute(f"SELECT 1 FROM {table} WHERE {predicate} LIMIT 1").fetchone(),
                    "Active work exists. Finish or stop it in T3 Code before installing.")


def app_pids(app, action="list"):
    return set(json.loads(run("/usr/bin/osascript", "-l", "JavaScript", "-e", APPKIT, app, BUNDLE_ID, action)))


def processes():
    return {int(pid): (int(ppid), command) for line in run("/bin/ps", "-axo", "pid=,ppid=,comm=").decode().splitlines()
            if len(parts := line.strip().split(None, 2)) == 3 for pid, ppid, command in [parts]}


def quit_app(app):
    tracked = app_pids(app)
    deadline = time.monotonic() + 40
    requested = False
    while True:
        current = processes()
        tracked.update(pid for pid, (_, command) in current.items() if command.startswith(str(app) + "/"))
        while children := {pid for pid, (parent, _) in current.items() if parent in tracked} - tracked:
            tracked.update(children)
        require(os.getpid() not in tracked, "Run this installer from a terminal outside T3 Code.")
        if not requested:
            app_pids(app, "quit")
            requested = True
        if not tracked.intersection(current) and not app_pids(app):
            return
        require(time.monotonic() < deadline, "T3 processes have not exited; no force quit was attempted.")
        time.sleep(0.25)


def exchange(app, candidate):
    require(app.stat().st_dev == candidate.stat().st_dev, "Atomic installation requires the same volume.")
    rename = ctypes.CDLL(None, use_errno=True).renameatx_np
    rename.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    if rename(-2, os.fsencode(app), -2, os.fsencode(candidate), 2):
        raise OSError(ctypes.get_errno(), os.strerror(ctypes.get_errno()))


def launch(app):
    run("/usr/bin/open", "-a", app)
    deadline, started = time.monotonic() + 25, None
    while time.monotonic() < deadline:
        if app_pids(app):
            started = started or time.monotonic()
            if time.monotonic() - started >= 5:
                return
        else:
            require(started is None, "The relaunched app exited during the startup check.")
        time.sleep(0.25)
    raise RuntimeError("The relaunched app did not appear in AppKit.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--app", type=Path, default=Path("/Applications/T3 Code (Beta).app"))
    parser.add_argument("--stage-only", type=Path, metavar="DIRECTORY", help="Create and verify a candidate without reading user data or quitting/installing/launching apps.")
    args = parser.parse_args()
    require(sys.platform == "darwin" and platform.machine() == "arm64", "Requires native Apple Silicon macOS Python.")
    app = args.app.expanduser().resolve(strict=True)
    dist = Path(__file__).resolve().parents[1] / "apps/server/dist"
    if args.stage_only:
        directory = args.stage_only.expanduser().resolve()
        require(not directory.is_relative_to(app), "Stage outside the source app.")
        directory.mkdir(parents=True, exist_ok=True)
        candidate = directory / app.name
        require(not candidate.exists() and not candidate.is_symlink(), "The staged app already exists; choose an empty destination.")
        try:
            stage(app, candidate, dist)
        except BaseException:
            if candidate.exists() and candidate != app:
                shutil.rmtree(candidate)
            raise
        print(f"Candidate: {candidate}")
        return
    require(app == Path("/Applications/T3 Code (Beta).app"), "--app is supported only with --stage-only.")
    directory = Path(tempfile.mkdtemp(prefix=".t3-routing-", dir=app.parent))
    candidate, exchanged, quit_started = directory / app.name, False, False
    identity = (app.stat().st_dev, app.stat().st_ino)
    try:
        stage(app, candidate, dist)
        idle_database()
        quit_started = bool(app_pids(app))
        quit_app(app)
        idle_database()
        require((app.stat().st_dev, app.stat().st_ino) == identity, "The installed app changed while staging; retry.")
        require(not app_pids(app), "T3 relaunched while preparing installation; retry.")
        exchange(app, candidate)
        exchanged = True
        launch(app)
    except BaseException:
        # Also recognize an exchange interrupted immediately after the atomic syscall.
        if candidate.exists() and (candidate.stat().st_dev, candidate.stat().st_ino) == identity:
            exchanged = True
        if exchanged:
            quit_app(app)
            exchange(app, candidate)
            exchanged = False
            quit_started = True
            print("The original app was restored after installation failed.", file=sys.stderr)
        if quit_started:
            launch(app)
        raise
    else:
        exchanged = False
        print("Installed and relaunched. Startup process check passed; settings and login files were not changed.")
    finally:
        if exchanged:
            print(f"Rollback could not complete. Original app retained at: {candidate}", file=sys.stderr)
        else:
            shutil.rmtree(directory)


if __name__ == "__main__":
    try:
        main()
    except (Exception, KeyboardInterrupt) as error:
        print(f"Installation stopped: {error}", file=sys.stderr)
        sys.exit(1)
