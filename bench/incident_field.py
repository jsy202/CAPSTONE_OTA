"""Real-board drill of the poster scenario (laptop = attacker + release server).

    laptop --7400--> Pi1 gateway --10.77.0.x ethernet--> Pi2 maintenance service (not on Wi-Fi)
    Pi1 central_incident: relays V3 to Pi2 and closes the gate when Pi2 reports a tampered slot.
    Pi2 rebuilds the slot from its write-protected backup by itself; nobody has to approve anything.

    --scenario delay    (poster condition A) the map is opened, V3 delays the cluster, V3 is rolled back, final V2.
    --scenario nodelay  (poster condition B) no map: V3 is healthy and committed; the tampered old slot is found and
                        rebuilt before the commit, and a later signed V2 is refused by the version policy, final V3.

    python -m bench.incident_field setup    CONFIG        # idempotent board preparation
    python -m bench.incident_field run      CONFIG --output DIR [--verdict forced|real] [--scenario delay|nodelay]
    python -m bench.incident_field teardown CONFIG

`--verdict forced` ends V3's trial with a scripted failure (the verdict is NOT a real CPU-contention
detection; result.json says forced_verdict: true). `--verdict real` is the Pi3 monitor + probation path.
CONFIG is a JSON file kept outside Git (hosts, key paths); see CONFIG_KEYS.
"""
from __future__ import annotations

import argparse
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
import secrets
import shlex
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

from capstone_ota.bundle import pack
from capstone_ota.debug_port import push
from dashboard.ivi.build import payload

ROOT = Path(__file__).resolve().parents[1]
CONFIG_KEYS = {"pi1_ssh", "pi2_ssh", "pi3_ssh", "laptop_ip", "release_dir"}
RUNTIME = "/home/otauser/capstone-incident"
IVI_ROOT = "/opt/capstone-ivi/device"
IVI_PUBLIC = "/opt/capstone-ivi/ivi-public.pem"
PI1_ETH, PI2_ETH = "10.77.0.1", "10.77.0.2"
MAINTENANCE_PORT, GATEWAY_PORT, SERVER_PORT = 7312, 7400, 8080
MARKER = "pi1-incident-repair"
PY = RUNTIME + "/venv/bin/python"
MONITOR_DIR = RUNTIME + "/monitor"
MONITOR_BASELINE = "/home/otauser/ivi-monitor/baseline.json"  # measured at 10 Hz with the cluster pinned to core 0 (2026-11-05, E4)
DEFAULT_PROFILE_HZ = 10
DRIVE_OFF_VIEW_SECONDS = 15    # after a restore the recording goes on this long, so the car is seen driving off again
VULNERABLE_HOLD_SECONDS = 20   # how long the V1 screen stays up after a failed defence before the run ends (the recording stops then)
TRIAL_SECONDS = 120        # how long Pi3 must watch a new image before it may pass: the overrun has to be CONFIRMED well inside this


def monitor_baseline_for(hz, cycle="synthetic"):
    """The monitor compares against a baseline measured at the same frame rate and on the same drive cycle
    (the needle moving more repaints more, which changes echo latency). bench.monitor_baseline makes one."""
    if hz == DEFAULT_PROFILE_HZ and cycle == "synthetic":
        return MONITOR_BASELINE
    suffix = "" if cycle == "synthetic" else f"-{cycle}"
    return f"/home/otauser/capstone-incident/monitor/baseline-{hz}hz{suffix}.json"


IVI_RUN = "/run/capstone-ivi"
MAP_FLAG = IVI_RUN + "/map_active"
DROPIN = "/run/systemd/system/{unit}.d/field-cpu.conf"
PI2_ROOT_TO_PI3 = ["ssh", "-F", "/dev/null", "-i", "/root/.ssh/capstone-source-ed25519", "-o", "IdentitiesOnly=yes",
                   "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", "-o", "StrictHostKeyChecking=yes",
                   "-o", "UserKnownHostsFile=/root/.ssh/capstone-verifier-known_hosts",
                   "-o", "HostKeyAlias=capstone-verifier"]


class Board:
    def __init__(self, ssh):
        if not isinstance(ssh, list) or not ssh or ssh[0] not in {"ssh", "/usr/bin/ssh"}:
            raise ValueError("a board must be an explicit ssh argument list")
        self.ssh = ssh

    def run(self, command, data=None, check=True, timeout=120):
        done = subprocess.run([*self.ssh, command], input=data, capture_output=True, text=True, timeout=timeout)
        if check and done.returncode:
            raise RuntimeError(f"remote exit {done.returncode}: {done.stderr[-800:]} {done.stdout[-400:]}")
        return done

    def write(self, path, text, mode="644"):
        self.run(f"umask 077; cat > {shlex.quote(path)} && chmod {mode} {shlex.quote(path)}", data=text)

    def put(self, path, data: bytes):
        done = subprocess.run([*self.ssh, f"mkdir -p {shlex.quote(str(Path(path).parent))} && cat > {shlex.quote(path)}"],
                              input=data, capture_output=True, timeout=120)
        if done.returncode:
            raise RuntimeError(f"upload failed: {done.stderr[-400:]!r}")


def load(path):
    config = json.loads(Path(path).read_text())
    if not CONFIG_KEYS <= config.keys():
        raise ValueError(f"config needs {sorted(CONFIG_KEYS)}")
    return config, {name: Board(config[f"{name}_ssh"]) for name in ("pi1", "pi2", "pi3")}


def gate_config(check_update, check_repair, recheck_update=None):
    update = {"public_key": IVI_PUBLIC, "check_command": check_update}
    if recheck_update is not None:
        update["recheck_command"] = recheck_update          # the old image's check after a rollback: shorter than the trial
    return {"checkout": RUNTIME, "python": RUNTIME + "/root-python", "root": IVI_ROOT, "central_host": PI1_ETH,
            "update": update, "repair": {"check_command": check_repair}}


def target_for(check, repair_check=None, recheck_update=None):
    """What Pi1's relay is told about Pi2. Must match gate_config(), which a test pins."""
    target = {"host": "pi2-incident", "checkout": RUNTIME, "python": RUNTIME + "/root-python", "root": IVI_ROOT,
              "public_key": IVI_PUBLIC, "check_command": check,
              "repair_check_command": repair_check or passing_recheck(), "application": "ivi"}
    if recheck_update is not None:
        target["recheck_command"] = recheck_update
    return target


def deploy(boards):
    """Install the current checkout as a wheel into each board's own venv (older environments are untouched)."""
    with tempfile.TemporaryDirectory(prefix="capstone-wheel-") as temporary:
        subprocess.run([sys.executable, "-m", "pip", "wheel", str(ROOT), "--no-deps", "-q", "-w", temporary], check=True)
        wheel = next(Path(temporary).glob("capstone_ota-*.whl"))
        for name, board in boards.items():
            board.run(f"mkdir -p {RUNTIME} && [ -x {PY} ] || python3 -m venv {RUNTIME}/venv")
            board.put(f"{RUNTIME}/{wheel.name}", wheel.read_bytes())
            board.run(f"{PY} -m pip install -q --disable-pip-version-check --force-reinstall --no-deps {RUNTIME}/{wheel.name}"
                      f" && {PY} -c 'import capstone_ota.ota_gate, capstone_ota.central_incident'", timeout=300)
    return {name: "installed" for name in boards}


def forced_failure(seconds):
    """V3's trial result: wait (the attack lands meanwhile), then report a failure. Scripted, not measured."""
    return [PY, "-c", f"import json,time;time.sleep({seconds});print(json.dumps({{'passed': False, 'error': 'forced field verdict'}}))"]


def probation_command(pi3_address, probation=TRIAL_SECONDS, max_total=TRIAL_SECONDS * 4, trace="probation-trace.jsonl"):
    """The real verifier: Pi2's probation supervisor reads the Pi3 monitor's verdict over SSH.

    Pinned to cores 1-3 (the cluster owns core 0), as in the 2026-11-05 field run, so the measurement does
    not itself starve the cluster. The Device appends the slot path as the last argument."""
    ssh = [*PI2_ROOT_TO_PI3, f"otauser@{pi3_address}"]
    return ["taskset", "-c", "1-3", PY, "-m", "capstone_ota.probation", "--pi3-ssh", json.dumps(ssh),
            "--verdict-path", MONITOR_DIR + "/verdict.json", "--reset-path", MONITOR_DIR + "/monitor.reset",
            "--trace-file", f"{RUNTIME}/{trace}", "--probation", str(probation), "--safe", "5",
            "--max-wait", "300", "--max-total", str(max_total), "--poll", "2"]


# Demo only: the device's documented vulnerable mode. Every device the CLI builds skips the recovery tree-hash check.
VULNERABLE_PATCH = (
    "from capstone_ota.cluster import ClusterDevice as _D\n"
    "_init = _D.__init__\n"
    "def _weak(self, *a, **k):\n"
    "    k['recovery_verification'] = False\n"
    "    _init(self, *a, **k)\n"
    "_D.__init__ = _weak\n")


def vulnerable_launcher_script():
    """The root launcher for --vulnerable: same `-m capstone_ota ...` arguments, devices built without the recovery check."""
    return ("#!/bin/sh\nshift 2\nexec sudo -n %s -c %s \"$@\"\n" % (PY, shlex.quote(
        VULNERABLE_PATCH + "import sys, runpy\nsys.argv = ['capstone_ota'] + sys.argv[1:]\n"
        "runpy.run_module('capstone_ota', run_name='__main__')\n")))


def passing_recheck():
    return [PY, "-c", "import json;print(json.dumps({'passed': True}))"]


def setup(config, boards):
    pi1, pi2 = boards["pi1"], boards["pi2"]
    installed = deploy(boards)
    pi2.write(RUNTIME + "/root-python", f'#!/bin/sh\nexec sudo -n {PY} "$@"\n', "755")
    pi2.write(RUNTIME + "/gate.json", json.dumps(gate_config(passing_recheck(), passing_recheck())))
    pi1.run("[ -e ~/.ssh/incident_pi2_ed25519 ] || ssh-keygen -q -t ed25519 -N '' -C " + MARKER + " -f ~/.ssh/incident_pi2_ed25519")
    public = pi1.run("cat ~/.ssh/incident_pi2_ed25519.pub").stdout.strip()
    host_key = " ".join(pi2.run("cat /etc/ssh/ssh_host_ed25519_key.pub").stdout.split()[:2])  # pinned from a trusted channel
    line = (f'from="{PI1_ETH}",restrict,command="{PY} -m capstone_ota.ota_gate --config {RUNTIME}/gate.json" {public}')
    pi2.run("cp -n ~/.ssh/authorized_keys ~/.ssh/authorized_keys.before-incident; "
            f"grep -v {shlex.quote(MARKER)} ~/.ssh/authorized_keys > ~/.ssh/authorized_keys.new; "
            f"printf '%s\\n' {shlex.quote(line)} >> ~/.ssh/authorized_keys.new && mv ~/.ssh/authorized_keys.new ~/.ssh/authorized_keys")
    pi1.write("/home/otauser/.ssh/known_hosts_incident", f"{PI2_ETH} {host_key}\n", "600")
    pi1.write("/home/otauser/.ssh/config", "Host pi2-incident\n    HostName " + PI2_ETH + "\n    User otauser\n"
              "    IdentityFile ~/.ssh/incident_pi2_ed25519\n    IdentitiesOnly yes\n"
              "    UserKnownHostsFile ~/.ssh/known_hosts_incident\n    StrictHostKeyChecking yes\n", "600")
    return {"deployed": installed, "pi1_key": public.split()[-1], "pi2_host_key_pinned": True}


def apply_demo_pace(pi2, config):
    """Demo pacing: slow the device's download and install stages so a viewer can see the bars fill (config key
    demo_pace {"download": s, "install": s, "park": s}). Without the key the file is removed and the stages run at full speed."""
    path = f"{IVI_ROOT}/demo-pace.json"
    pace = config.get("demo_pace")
    if pace:
        pi2.run(f"printf '%s' {shlex.quote(json.dumps(pace))} | sudo -n tee {path} >/dev/null")
    else:
        pi2.run(f"sudo -n rm -f {path}; true", check=False)


def wifi_address(board):
    """The board's Wi-Fi IPv4 address (the one the laptop and the other boards reach it on)."""
    return board.run("ip -4 -o addr show wlan0 | awk '{print $4}' | cut -d/ -f1").stdout.strip()


def serve_releases(directory, host, port):
    """The laptop's plain OTA release server (signed releases under DIRECTORY/releases/...). Nothing is asked of a person."""
    class Quiet(SimpleHTTPRequestHandler):
        def log_message(self, *_args):
            pass
    return ThreadingHTTPServer((host, port), partial(Quiet, directory=str(directory)))


PROFILE_HOLD = RUNTIME + "/profile.hold"       # while this file exists on Pi1 the simulated vehicle stands still
HOLD_AFTER_STOPPED_S = 6.0                     # confirmed overrun and standing still this long: the rollback is imminent
HOLD_MAX_S = 300.0                             # the car is never held longer than this, whatever happens
RESTORED_STAGES = ("rolled_back", "committed")   # rollback AND the check after it are complete (both gauges 100%): drive on


class ProfileHold:
    """Keeps the simulated car standing still from the moment a rollback becomes certain until the cluster is back.

    The rollback and a refused recovery's repair take about a minute with the cluster off. If the drive profile kept
    going the car would be at 80 km/h when the cluster returns; held, it comes back at 0 and drives off from there.
    One hold per run: the monitor may keep saying "confirmed" for a while after the restore."""

    def __init__(self, set_hold, clear_hold, clock=time.time, max_s=HOLD_MAX_S):
        self._set, self._clear, self._clock, self._max_s = set_hold, clear_hold, clock, max_s
        self.holding, self.done, self._since = False, False, 0.0

    def step(self, verdict, stage):
        if self.done:
            return
        if not self.holding:
            if verdict and verdict.get("state") == "confirmed" and (verdict.get("bus_stopped_s") or 0) >= HOLD_AFTER_STOPPED_S:
                self._set()
                self.holding, self._since = True, self._clock()
            return
        if stage in RESTORED_STAGES or self._clock() - self._since > self._max_s:
            self.finish()

    def finish(self):
        if self.holding:
            self._clear()
            self.holding = False
        self.done = True


INSTALL_STOP_STAGES = ("archive_verify", "install")                       # download complete: the car must stand
BOOTED_STAGES = ("trial", "verify", "committed", "recover", "recheck", "rolled_back")   # the new (or restored) image runs
RUNNING_NEW_STAGES = ("trial", "verify")   # only seen once an update is under way (never left over from a previous run)
DRIVE_OFF_AFTER_S = 4.0     # the new image shows 0 km/h for a moment before the car accelerates


class InstallHold:
    """Keeps the simulated car standing still from the finished download until the new image has booted.

    An update is installed standing still: download complete -> the car brakes to 0 -> install, switch (cluster off),
    boot at 0 km/h -> a few seconds later the car accelerates. Stage-driven, once per run; the rollback hold
    (ProfileHold) is separate and may follow later."""

    def __init__(self, set_hold, clear_hold, clock=time.time, max_s=HOLD_MAX_S, drive_off_after_s=DRIVE_OFF_AFTER_S):
        self._set, self._clear, self._clock = set_hold, clear_hold, clock
        self._max_s, self._drive_off_after_s = max_s, drive_off_after_s
        self.holding, self.done, self._since, self._booted = False, False, 0.0, None

    def step(self, stage):
        if self.done:
            return
        if not self.holding:
            if stage in INSTALL_STOP_STAGES:
                self._set()
                self.holding, self._since = True, self._clock()
            elif stage in RUNNING_NEW_STAGES:
                self.finish()      # the poll missed the install: nothing left to hold, the rollback hold must still work
            return
        if stage in BOOTED_STAGES and self._booted is None:
            self._booted = self._clock()
        if (self._booted is not None and self._clock() - self._booted >= self._drive_off_after_s) \
                or self._clock() - self._since > self._max_s:
            self.finish()

    def finish(self):
        if self.holding:
            self._clear()
            self.holding = False
        self.done = True


def pi2_stage(pi2):
    """The device's current stage (display and pacing only), or None when it cannot be read."""
    try:
        done = pi2.run(f"sudo -n cat {IVI_ROOT}/progress.json", check=False, timeout=20)
        return json.loads(done.stdout).get("stage") if done.returncode == 0 else None
    except (ValueError, OSError, subprocess.SubprocessError):
        return None


def run_profile_hold(boards, stop):
    """Thread body: stop the car for the install, and again for a rollback, by watching the device stage and the Pi3
    verdict; the hold file on Pi1 is what the drive profile obeys."""
    pi1, pi2, pi3 = boards["pi1"], boards["pi2"], boards["pi3"]
    set_hold = lambda: pi1.run(f"touch {PROFILE_HOLD}", check=False)      # noqa: E731
    clear_hold = lambda: pi1.run(f"rm -f {PROFILE_HOLD}", check=False)    # noqa: E731
    install, rollback = InstallHold(set_hold, clear_hold), ProfileHold(set_hold, clear_hold)
    try:
        while not stop.is_set():
            stage = pi2_stage(pi2)
            install.step(stage)
            if install.done:
                rollback.step(pi3_verdict(pi3), stage if rollback.holding else None)
            stop.wait(1.5)
    finally:
        install.finish()
        rollback.finish()


def start_real_services(boards, log, hz=DEFAULT_PROFILE_HZ, cycle="synthetic"):
    """Cluster pinned to core 0, IVI V2, Pi1 drive profile and the Pi3 monitor. Returns what was changed."""
    pi1, pi2, pi3 = boards["pi1"], boards["pi2"], boards["pi3"]
    for name in ("__init__.py", "drive_cycle.py", "play_profile.py"):
        pi1.put(f"{RUNTIME}/bench/{name}", (ROOT / "bench" / name).read_bytes())
    pi2.run("sudo systemctl stop capstone-ivi.service capstone-cluster.service; true", check=False)
    for unit, cpus in (("capstone-cluster.service", "0"), ("capstone-cluster-display.service", "1-3")):
        path = DROPIN.format(unit=unit)
        pi2.run(f"sudo mkdir -p {shlex.quote(path.rsplit('/', 1)[0])} && printf '[Service]\\nCPUAffinity={cpus}\\n' "
                f"| sudo tee {shlex.quote(path)} >/dev/null")
    pi2.run("sudo systemctl daemon-reload && sudo systemctl restart capstone-cluster-display.service "
            "&& sudo systemctl start capstone-cluster.service && sudo systemctl start capstone-ivi.service")
    # Kill in its own call: `pkill -f` would also match the shell whose command line holds the start command.
    pi3.run("pkill -f '[m]onitor.service'; true", check=False)
    pi3.run(f"mkdir -p {MONITOR_DIR} && rm -f {MONITOR_DIR}/monitor.reset; "
            f"nohup setsid {PY} -m capstone_ota.monitor.service --baseline {monitor_baseline_for(hz, cycle)} --out-dir {MONITOR_DIR} "
            f"> {MONITOR_DIR}/monitor.log 2>&1 < /dev/null & echo started")
    pi1.run("pkill -f '[p]lay_profile'; true", check=False)
    pi1.run(f"rm -f {PROFILE_HOLD}", check=False)                      # a stale hold would start the car standing still
    # No `cd ... &&` before the `&`: that backgrounds a subshell that keeps the ssh channel open forever.
    pi1.run(f"PYTHONPATH={RUNTIME} nohup setsid {PY} -m bench.play_profile --channel can0 --hz {hz} "
            f"--cycle {cycle} --hold-file {PROFILE_HOLD} > {RUNTIME}/profile.log 2>&1 < /dev/null & echo started")
    log("[services] cluster(core 0) + IVI V2 on Pi2, Pi3 monitor, Pi1 drive profile started")


def stop_real_services(boards):
    pi1, pi2, pi3 = boards["pi1"], boards["pi2"], boards["pi3"]
    pi1.run("pkill -f '[p]lay_profile'; true", check=False)
    pi3.run("pkill -f '[m]onitor.service'; true", check=False)
    pi2.run(f"rm -f {MAP_FLAG} 2>/dev/null; sudo systemctl stop capstone-ivi.service capstone-cluster.service; "
            + "; ".join(f"sudo rm -rf {shlex.quote(DROPIN.format(unit=u).rsplit('/', 1)[0])}"
                        for u in ("capstone-cluster.service", "capstone-cluster-display.service"))
            + "; sudo systemctl daemon-reload; sudo systemctl restart capstone-cluster-display.service; true", check=False)


SCREEN = RUNTIME + "/screen"
COCKPIT_FILES = ("Cockpit.qml", "Transitions.js", "fonts/SpaceGrotesk-Bold.ttf", "fonts/SpaceGrotesk-Medium.ttf",
                 "fonts/DMSans-Regular.ttf", "fonts/DMSans-Medium.ttf", "fonts/DMMono-Medium.ttf")


def version_labels(config):
    """Release version -> product name for the cockpit (read from the signed releases, plus the attack image)."""
    labels = {ATTACK_VERSION: "V1"}
    for name, label in (("v2", "V2"), ("v3", "V3")):
        meta = Path(config["release_dir"]) / "releases" / name / "release.json"
        labels[json.loads(meta.read_text())["version"]] = label
    return labels


def shown_version(config, version):
    """What people read: the product name (V1/V2/V3), never the build number. Unknown versions stay as they are."""
    try:
        return version_labels(config).get(version, version)
    except (OSError, ValueError, KeyError):
        return version


def shown_status(config, status):
    """A copy of a device status whose versions read V1/V2/V3 (for logs and printed results)."""
    return {key: shown_version(config, value) if key in ("version", "trial_version", "candidate") and isinstance(value, str) else value
            for key, value in status.items()}


def feeder_command(pi3_address, interval=0.5, ivi_ui=None, labels=None, recheck_s=0):
    """Collects what the cockpit shows (cluster capture, Pi3 verdict, update progress). Display only: it never decides."""
    ssh = [*PI2_ROOT_TO_PI3, f"otauser@{pi3_address}"]
    return ["taskset", "-c", "1-3", "/usr/bin/python3", "-m", "bench.cockpit_feeder",
            "--cluster-socket", "/run/capstone-cluster/model.sock", "--pi3-ssh", json.dumps(ssh),
            "--verdict-path", MONITOR_DIR + "/verdict.json",
            *(["--ivi-ui", str(ivi_ui)] if ivi_ui else []),
            *(["--version-labels", json.dumps(labels)] if labels else []), *(["--recheck-seconds", str(recheck_s)] if recheck_s else []),
            "--interval", str(interval)]


def map_flag_active(content):
    """Same rule as dashboard/ivi/ivi.py: the file exists (content is not None) and its text is not "0"."""
    return content is not None and content.strip() != "0"


def wait_for_map_click(read_flag, timeout=900, interval=1.0):
    """Poll the flag content (None = missing) until the user's tap on the map tile makes it active."""
    if not wait_for(lambda: map_flag_active(read_flag()), timeout, interval):
        raise SystemExit(f"nobody tapped the map (navigation) tile within {timeout:.0f} s; {MAP_FLAG} never became active")
    return True


VDISPLAY = ":94"


def virtual_display_command(display=VDISPLAY):
    """A private virtual X display for the cockpit when no monitor is attached (no network listener, local socket only)."""
    return ["/usr/bin/Xvfb", display, "-screen", "0", "2160x1440x24", "-ac", "-nolisten", "tcp"]


def fit_to_virtual_display(qml):
    """No window manager on the virtual display, so a fullscreen request is ignored and the window stays tiny: ask for the size."""
    if "visibility: Window.FullScreen;" not in qml:
        raise ValueError("Cockpit.qml no longer has the fullscreen request this patch expects")
    return qml.replace("visibility: Window.FullScreen;", "width: 2160; height: 1440;", 1)


def cockpit_ui_command(display=None):
    """The whole monitoring screen: fullscreen on the HDMI monitor's own desktop session, or on a private virtual display."""
    env = (f"QT_QPA_PLATFORM=xcb QT_QUICK_BACKEND=software DISPLAY={display}" if display
           else "QT_QPA_PLATFORM=wayland XDG_RUNTIME_DIR=/run/user/1000 WAYLAND_DISPLAY=wayland-0")
    return (f"cd {SCREEN}/cockpit 2>/dev/null; env {env} "
            f"QML_XHR_ALLOW_FILE_READ=1 QML_XHR_ALLOW_FILE_WRITE=1 nohup setsid taskset -c 1-3 qmlscene {SCREEN}/cockpit/Cockpit.qml "
            f"> {SCREEN}/ui.log 2>&1 < /dev/null & echo started")


def start_screen(boards, pi3_ip, log, interval=0.1, ivi_ui=None, virtual=False, labels=None):
    pi2 = boards["pi2"]
    for name in ("__init__.py", "cockpit_feeder.py"):
        pi2.put(f"{SCREEN}/bench/{name}", (ROOT / "bench" / name).read_bytes())
    for name in COCKPIT_FILES:
        pi2.put(f"{SCREEN}/cockpit/{name}", (ROOT / "dashboard/cockpit" / name).read_bytes())
    site = f"{RUNTIME}/venv/lib/python3.11/site-packages"
    pi2.run("sudo systemctl stop field-cockpit-feeder.service 2>/dev/null; sudo rm -f /run/cockpit/extra.jsonl; true", check=False)
    pi2.run("sudo systemd-run --quiet --collect --unit field-cockpit-feeder "
            f"-p WorkingDirectory={SCREEN} -p Environment=PYTHONPATH={SCREEN}:{site} "
            "-p Environment=XAUTHORITY=/var/lib/capstone-app/Xauthority " + shlex.join(feeder_command(pi3_ip, interval, ivi_ui, labels)))
    pi2.run("pkill -f '[q]mlscene.*Cockpit.qml'; true", check=False)
    if virtual:
        pi2.put(f"{SCREEN}/cockpit/Cockpit.qml",
                fit_to_virtual_display((ROOT / "dashboard/cockpit/Cockpit.qml").read_text()).encode())
        pi2.put(f"{SCREEN}/xclick.py", (ROOT / "bench" / "xclick.py").read_bytes())
        pi2.run("sudo systemctl stop field-cockpit-display.service 2>/dev/null; true", check=False)
        pi2.run("sudo systemd-run --quiet --collect --unit field-cockpit-display -p CPUAffinity=1-3 "
                + shlex.join(virtual_display_command()))
        time.sleep(2)
        pi2.run(cockpit_ui_command(VDISPLAY))
        log(f"[screen] cockpit feeder + monitoring screen started on Pi2's virtual display {VDISPLAY} (no monitor attached)")
    else:
        pi2.run(cockpit_ui_command())
        log("[screen] cockpit feeder + fullscreen monitoring screen started on Pi2's HDMI monitor")


TAMPER_LINES = {   # what the vehicle says once a tampered slot was found
    "tamper_detected": "V1 감지 · 해시 불일치 · 디버깅 포트 차단",
}


def port_line(entry):
    """One short cockpit line for a gateway log entry, or None for noise (a bare port probe has no payload)."""
    if entry.get("event") == "gateway_closed":
        return "디버깅 포트 닫힘"
    said = TAMPER_LINES.get(entry.get("event"))
    if said:
        return said
    if entry.get("event") != "request" or not entry.get("slot"):
        return None
    source = str(entry.get("source", "?")).rsplit(":", 1)[0]
    if "gateway closed" in str(entry.get("response")):
        return f"디버깅 포트 · 닫힌 포트 접속 거부 ({source})"
    if entry.get("response") == "OK":
        return f"디버깅 포트 · 슬롯 {entry['slot']} 이미지 수신 ({source})"
    return f"디버깅 포트 · 요청 거부 ({source})"


def gateway_final_line():
    return f"디버깅 포트 {GATEWAY_PORT} 닫힘 · 게이트웨이 종료"


def show_port(pi2, text):
    """Append one line to the cockpit's log (the feeder reads it; display only)."""
    row = json.dumps({"text": text}, ensure_ascii=False)  # the feeder stamps Pi2's own clock, not the laptop's
    pi2.run("sudo mkdir -p /run/cockpit && sudo tee -a /run/cockpit/extra.jsonl >/dev/null", data=row + "\n", check=False, timeout=20)


def relay_lines(entries):
    """The cockpit lines for new gateway log entries."""
    return [text for text in map(port_line, entries) if text]


def watch_gateway(pi1, pi2, stop):
    """Relay what Pi1's real gateway log says to the Pi2 cockpit, once per entry."""
    seen = 0
    while not stop.is_set():
        try:
            lines = pi1.run(f"cat {RUNTIME}/gateway.jsonl 2>/dev/null", check=False, timeout=15).stdout.splitlines()
            for text in relay_lines([json.loads(line) for line in lines[seen:]]):
                show_port(pi2, text)
            seen = len(lines)
        except (ValueError, OSError, subprocess.SubprocessError):
            pass
        stop.wait(1.0)


def click_pi2(boards, x, y, button=1):
    """A real pointer click on the cockpit's virtual display (what a mouse would send)."""
    done = boards["pi2"].run(f"python3 {SCREEN}/xclick.py {VDISPLAY} {int(x)} {int(y)} {int(button)}", check=False, timeout=30)
    if done.returncode:
        raise RuntimeError("click failed: " + (done.stderr or done.stdout)[-300:])


MAP_TILE = (1050, 1387)         # the navigation tile in the IVI dock, in cockpit pixels (the screen is 2160x1440)
POINTER_LEAD_SECONDS = 8         # the map tap comes this long after V3 starts its trial, so the viewer sees V3 running first


def pointer_click_pi2(boards, x, y):
    """A real click on Pi2's HDMI monitor through a virtual pointer: Pi2 has no mouse or touch panel to tap with."""
    pi2 = boards["pi2"]
    pi2.put(f"{SCREEN}/uinput_click.py", (ROOT / "bench" / "uinput_click.py").read_bytes())
    done = pi2.run(f"sudo -n python3 {SCREEN}/uinput_click.py {int(x)} {int(y)}", check=False, timeout=30)
    if done.returncode:
        raise RuntimeError("click failed: " + (done.stderr or done.stdout)[-300:])


def v3_on_screen(status_text):
    """True once the IVI that runs on Pi2 is the one with a map (V3): its status file says map_enabled. V2 has no map."""
    try:
        return json.loads(status_text).get("map_enabled") is True
    except (TypeError, ValueError, AttributeError):
        return False


def open_map_by_pointer(read_status, read_flag, tap, lead=POINTER_LEAD_SECONDS, settle=3.0, ready_timeout=120.0,
                        check_timeout=6.0, interval=0.5, tries=3):
    """Tap the map tile with the virtual pointer, but only while V3 is on the screen: a tap on V2's screen opens nothing
    (V2 has no map) and a tap during the switch from V2 to V3 is lost. Repeat a tap that did not open the map.
    Returns how many taps it took."""
    if not wait_for(lambda: v3_on_screen(read_status()), ready_timeout, interval):
        raise SystemExit("V3 never appeared on Pi2's screen, so the map tile was not tapped")
    time.sleep(lead)       # the viewer sees V3 running first
    time.sleep(settle)     # the screen has finished switching to V3's pages
    for taps in range(1, tries + 1):
        tap()
        if wait_for(lambda: map_flag_active(read_flag()), check_timeout, interval):
            return taps
    raise SystemExit(f"the map did not open after {tries} taps on the map tile ({MAP_FLAG} stayed inactive)")


def stop_screen(boards):
    pi2 = boards["pi2"]
    pi2.run("sudo systemctl stop field-cockpit-display.service 2>/dev/null; true", check=False)
    pi2.run("sudo systemctl stop field-cockpit-feeder.service 2>/dev/null; true", check=False)
    pi2.run("pkill -f '[q]mlscene.*Cockpit.qml'; true", check=False)


def pi3_verdict(pi3):
    try:
        done = pi3.run(f"cat {MONITOR_DIR}/verdict.json", check=False, timeout=20)
        return json.loads(done.stdout)
    except (ValueError, subprocess.SubprocessError):  # a slow ssh is one missing sample, not the end of the run
        return None


def healthy(verdict):
    """A fresh monitor verdict that has seen both frames of the cluster path (not blind, pairs measured)."""
    # The monitor's states: observing (healthy so far), suspect, confirmed, blind (cannot see the bus).
    return bool(verdict and verdict.get("frames", 0) > 0 and verdict.get("state") == "observing"
                and abs(time.time() - verdict.get("now", 0)) < 5 and verdict.get("recent_delay_ms") is not None)


def teardown(config, boards):
    boards["pi2"].run("sudo systemctl stop field-maintenance.service 2>/dev/null; "
                      f"grep -v {shlex.quote(MARKER)} ~/.ssh/authorized_keys > ~/.ssh/authorized_keys.new && "
                      "mv ~/.ssh/authorized_keys.new ~/.ssh/authorized_keys; true", check=False)
    boards["pi1"].run("pkill -f '[c]apstone_ota.central_incident'; true", check=False)
    stop_real_services(boards)
    stop_screen(boards)  # the screen stays up after a run so the result can be read; teardown ends it
    return {"authorized_key_removed": True, "real_services_stopped": True}


def reachable(host, port, timeout=2.0):
    import socket
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def wait_for(predicate, timeout, interval=0.5):
    end = time.time() + timeout
    while time.time() < end:
        value = predicate()
        if value:
            return value
        time.sleep(interval)
    return None


def recovery_slot(baseline):
    """The slot a rollback returns to is the one holding the committed release (the slots swap with every update, so a fixed letter misses)."""
    slot = baseline.get("active_slot")
    if slot not in ("A", "B"):
        raise SystemExit("cannot tell which slot holds the committed release: " + json.dumps(baseline))
    return slot


def integrity_command():
    """The device's own start-up recovery check (no URL, so nothing is installed). `status` alone never checks the slot tree."""
    return ["cd", RUNTIME, "&&", "./root-python", "-m", "capstone_ota", "--root", IVI_ROOT, "ivi-update",
            "--check-command", shlex.quote(json.dumps(passing_recheck()))]


def check_committed_slot(pi2):
    done = pi2.run(" ".join(integrity_command()), check=False, timeout=120)
    try:  # the CLI exits 2 for result=rolled_back (a valid stable state), so judge the answer, not the exit code
        healthy_answer = json.loads(done.stdout).get("phase") == "stable"
    except ValueError:
        healthy_answer = False
    if "OTA error" in done.stderr or not healthy_answer:
        raise SystemExit("Pi2's committed slot fails its recorded tree hash, so the device refuses updates (a previous run left it "
                         "tampered). Restore it before running: " + (done.stderr or done.stdout)[-300:].strip())


def restore_committed_slot(config, pi2, log=print):
    """Put the committed release's exact files back into the active slot (after a --vulnerable demo left the attacker's image).

    Uses the device's own extractor (a plain `tar -x` gives other file modes and so another tree hash), into a fresh
    folder, then runs the device's own recovery check to prove the tree matches its record again."""
    status = pi2_status(pi2)
    label = "v2"  # the baseline every drill starts from; a committed V3 is not restorable by this helper
    meta = json.loads((Path(config["release_dir"]) / "releases" / label / "release.json").read_text())
    if status["version"] != meta["version"]:
        raise SystemExit(f"Pi2 is at {status['version']}, this helper restores {meta['version']} only")
    archive = Path(config["release_dir"]) / "releases" / label / "app.tar.gz"
    remote_archive = f"{RUNTIME}/restore-{label}.tar.gz"
    pi2.put(remote_archive, archive.read_bytes())
    slot = f"{IVI_ROOT}/slots/{status['active_slot']}"
    code = ("import shutil, sys\nfrom pathlib import Path\nfrom capstone_ota.bundle import extract\n"
            f"slot = Path({slot!r})\nshutil.rmtree(slot)\nextract(Path({remote_archive!r}), slot)\nprint('restored', slot)\n")
    done = pi2.run(f"sudo -n {PY} -", data=code)
    log("[restore] " + done.stdout.strip())
    check_committed_slot(pi2)
    log("[restore] slot matches its recorded tree hash")


def pi2_status(pi2):
    # `status` exits 2 for a rolled_back device (a valid, stable state), so read the answer, not the exit code.
    done = pi2.run(f"cd {RUNTIME} && ./root-python -m capstone_ota --root {IVI_ROOT} status", check=False)
    try:
        return json.loads(done.stdout)
    except ValueError as exc:
        raise RuntimeError(f"cannot read Pi2 status: {done.stderr[-300:]}") from exc


DEFAULT_BASELINE = "2.0.0"
ATTACK_VERSION = "1.0.0"


def baseline_version(config):
    """The IVI version Pi2 must be committed at (config key "baseline_version", default unchanged)."""
    return str(config.get("baseline_version", DEFAULT_BASELINE))


def release_labels(config):
    """Committed version -> release directory name (used for the product names on screen)."""
    return {baseline_version(config): "v2"}


def attack_version(baseline):
    """The planted image must be an OLDER version than the baseline, or the device would not treat it as a downgrade."""
    from capstone_ota.bundle import version_key
    if version_key(ATTACK_VERSION) >= version_key(baseline):
        raise SystemExit(f"the attack image {ATTACK_VERSION} must be older than the baseline {baseline}")
    return ATTACK_VERSION


def attack_payload(staging):
    """The planted image is the real V1 build (radio screen), i.e. what would run if the rollback defence failed."""
    return payload(staging, "V1")


def require_baseline(status, config):
    wanted = baseline_version(config)
    if status["version"] != wanted or status["phase"] != "stable":
        raise SystemExit(f"Pi2 IVI is not at a stable baseline {wanted}: " + json.dumps(status))


DELAY_PHASES = ("before", "during", "after")   # before the problem, while it lasts, after it was dealt with
NODELAY_LEAD_SECONDS = 20.0                   # condition B: healthy V3 before the attack, so "before" has delay readings
AFTER_SAMPLE_SECONDS = 20.0                    # sampling goes on this long once the problem is dealt with


def summarize_delay(samples):
    """Per phase: how many delay readings, mean, median, max, how many were over the 100 ms limit, and how many were
    missing. A missing reading (no answer paired yet) is counted as missing, never as a delay of zero."""
    summary = {}
    for phase in DELAY_PHASES:
        rows = [row.get("delay_ms") for row in samples if row.get("phase") == phase]
        values = sorted(float(v) for v in rows if v is not None)
        middle = len(values) // 2
        summary[phase] = {
            "samples": len(values),
            "mean_ms": round(sum(values) / len(values), 1) if values else None,
            "median_ms": (values[middle] if len(values) % 2 else (values[middle - 1] + values[middle]) / 2) if values else None,
            "max_ms": values[-1] if values else None,
            "over_100_ms": sum(1 for v in values if v > 100.0),
            "missing": len(rows) - len(values)}
    return summary


def write_delay_log(directory, samples):
    """delay-log.csv: every Pi3 delay reading of the run with the phase it was taken in."""
    path = Path(directory) / "delay-log.csv"
    lines = ["t,phase,delay_ms,state"]
    for row in samples:
        delay = "" if row.get("delay_ms") is None else row["delay_ms"]
        lines.append(f"{row.get('t')},{row.get('phase')},{delay},{row.get('state') or ''}")
    path.write_text("\n".join(lines) + "\n")
    return path


def offer_old_release(pi1, release_url, log=print):
    """Poster condition B, last step: a validly signed V2 is offered after V3 became final; the version policy must refuse it."""
    command = shlex.join([PY, "-m", "capstone_ota", "forward", release_url, "--public-key", RUNTIME + "/ivi-public.pem",
                          "--target", RUNTIME + "/target.json", "--bind", PI1_ETH, "--advertise", PI1_ETH])
    answer = pi1.run(f"cd {RUNTIME} && {command} 2>&1", check=False, timeout=400)
    refused = answer.returncode != 0
    return {"refused": refused, "output": answer.stdout.strip()[-400:]}


def run(config, boards, output, verdict="forced", attack=True, log=print, screen=False,
        map_trigger="script", virtual_screen=False, vulnerable=False, scenario="delay"):
    output = Path(output).absolute()
    output.mkdir(parents=True, exist_ok=False)
    pi1, pi2 = boards["pi1"], boards["pi2"]
    releases = Path(config["release_dir"])
    laptop = config["laptop_ip"]
    steps = []

    def note(step, **fields):
        steps.append({"step": step, "time": time.time(), **fields})
        log(f"[{step}] " + " ".join(f"{k}={v}" for k, v in fields.items() if k != "detail"))

    baseline = pi2_status(pi2)
    require_baseline(baseline, config)
    attack_as = attack_version(baseline_version(config))
    check_committed_slot(pi2)
    attack_slot = recovery_slot(baseline)
    note("baseline", status=shown_status(config, baseline), attack_slot=attack_slot)
    if screen:
        stop_screen(boards)  # the last run's screen stays up so its result can be read; do not show it as if it were this run
    if vulnerable:
        if not (attack and verdict == "real" and screen):
            raise SystemExit("--vulnerable needs the attack, --verdict real and --screen (it shows what the defence failure looks like)")
        pi2.write(RUNTIME + "/root-python", vulnerable_launcher_script(), "755")
        note("vulnerable_device", recovery_verification=False,
             warning="DEMO ONLY: this device skips the recovery tree-hash check; Pi2's slot is left unrestored by design")

    # Attack image: an older, validly signed IVI tree (the attacker already owns it).
    key = releases / "keys/ivi-private.pem"
    staging = output / "attack-payload"
    attack_payload(staging)
    pack(staging, output / "attack/v1", attack_as, 1, key)
    archive = output / "attack/v1/app.tar.gz"

    # The laptop only serves the signed releases; Pi1 downloads from it over Wi-Fi (nobody approves anything).
    server = serve_releases(releases, laptop, SERVER_PORT)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    server_url = f"http://{laptop}:{SERVER_PORT}"
    note("release_server", url=server_url)

    gateway_stop = threading.Event()
    hold_stop = threading.Event()        # ends the thread that holds the simulated car still during a rollback
    result = {"verdict_mode": verdict, "forced_verdict": verdict == "forced", "scenario": scenario, "steps": steps}
    try:
        # Pi2: maintenance service on the Pi1 link only; gate pinned for exactly this run.
        pi2.run("sudo systemctl stop field-maintenance.service 2>/dev/null; true", check=False)
        pi2.run(f"sudo rm -f {IVI_ROOT}/debug_port.closed")   # a service-centre action: the port may be used again for this drill
        pi2.run(f"sudo systemd-run --quiet --collect --unit field-maintenance {PY} -m capstone_ota.debug_port "
                f"--device-root {IVI_ROOT} --bind {PI2_ETH} --port {MAINTENANCE_PORT}")
        if verdict == "forced":
            trial, recheck = forced_failure(25), passing_recheck()
        else:
            start_real_services(boards, log, hz=int(config.get("profile_hz", DEFAULT_PROFILE_HZ)),
                                cycle=config.get("profile_cycle", "synthetic"))
            apply_demo_pace(pi2, config)
            threading.Thread(target=run_profile_hold, args=(boards, hold_stop), daemon=True).start()
            pi3_ip = wifi_address(boards["pi3"])
            if screen:
                start_screen(boards, pi3_ip, log, virtual=virtual_screen, labels=version_labels(config))
                show_port(pi2, f"정비 포트 {MAINTENANCE_PORT} 열림 · 이더넷 전용")
            trial = probation_command(pi3_ip)
            recheck = passing_recheck()      # no second watch after a rollback: the rollback itself is the end
            seen = wait_for(lambda: healthy(pi3_verdict(boards["pi3"])), 90, 3.0)
            note("monitor_health", healthy=bool(seen), verdict=pi3_verdict(boards["pi3"]))
            if not seen:
                raise SystemExit("the Pi3 monitor does not see both the vehicle input and the cluster answer")
        pi2.write(RUNTIME + "/gate.json", json.dumps(gate_config(trial, recheck, recheck_update=recheck)))

        # Pi1: target, keys, and the one process that runs gateway + relay + responder.
        pi1.write(RUNTIME + "/ivi-public.pem", (releases / "keys/ivi-public.pem").read_text())
        pi1.write(RUNTIME + "/target.json", json.dumps(target_for(trial, recheck, recheck_update=recheck)))
        pi1.run(f"rm -f {RUNTIME}/result.json {RUNTIME}/gateway.jsonl {RUNTIME}/central.log")
        command = shlex.join([
            PY, "-m", "capstone_ota.central_incident",
            "--target", RUNTIME + "/target.json", "--release-url", server_url + "/releases/v3",
            "--release-public-key", RUNTIME + "/ivi-public.pem",
            "--listen", f"0.0.0.0:{GATEWAY_PORT}", "--upstream", f"{PI2_ETH}:{MAINTENANCE_PORT}",
            "--gateway-log", RUNTIME + "/gateway.jsonl", "--result-out", RUNTIME + "/result.json",
            "--bind", PI1_ETH, "--advertise", PI1_ETH, "--linger", "60"])
        pi1.run(f"nohup setsid {command} > {RUNTIME}/central.log 2>&1 < /dev/null & echo started")
        pi1_wifi = wifi_address(pi1)
        if not wait_for(lambda: reachable(pi1_wifi, GATEWAY_PORT), 30):
            raise SystemExit("Pi1 gateway did not come up: " + pi1.run(f"tail -5 {RUNTIME}/central.log", check=False).stdout)
        pi2_wifi = wifi_address(pi2)
        note("exposure", gateway_reachable_from_laptop=reachable(pi1_wifi, GATEWAY_PORT),
             pi2_maintenance_reachable_from_laptop=reachable(pi2_wifi, MAINTENANCE_PORT),
             pi2_maintenance_listening_on=pi2.run(f"ss -ltn | grep ':{MAINTENANCE_PORT} ' || true").stdout.split()[3:4])

        if screen:
            show_port(pi2, f"디버깅 포트 {GATEWAY_PORT} 열림 · Wi-Fi에서 접속 가능")
            threading.Thread(target=watch_gateway, args=(pi1, pi2, gateway_stop), daemon=True).start()

        # V3's trial is running on Pi2 (relayed by Pi1); wait for it, then attack through the gateway.
        in_trial = wait_for(lambda: '"stage": "verify"' in pi2.run(f"sudo cat {IVI_ROOT}/progress.json", check=False).stdout, 120)
        note("v3_in_trial", seen=bool(in_trial))
        timeline, watching = [], {"on": True}

        def finish_delay_log():
            if verdict != "real":
                return
            result["delay_phases"] = summarize_delay(timeline)
            result["delay_log"] = str(write_delay_log(output, timeline))
            for name, row in result["delay_phases"].items():
                note("delay_" + name, **row)
        phase = {"name": "before"}       # the delay log's phase: set to "during" when the problem starts, "after" when it is dealt with

        def watch():
            while watching["on"]:
                v = pi3_verdict(boards["pi3"]) if verdict == "real" else None
                if v:
                    timeline.append({"t": time.time(), "phase": phase["name"], "delay_ms": v.get("recent_delay_ms"),
                                     **{k: v.get(k) for k in (
                        "state", "cls", "fired", "confirm_t", "monitored_s", "recent_delay_ms", "bus_speed", "bus_stopped_s")}})
                time.sleep(0.5)

        def phase_to(name):
            phase["name"] = name
            note("delay_phase", phase=name)
        threading.Thread(target=watch, daemon=True).start()
        if attack and scenario == "nodelay":
            time.sleep(NODELAY_LEAD_SECONDS)   # condition B: V3 runs healthy for a while first, so the log has a "before"
        if attack:
            result["attack_slot"] = attack_slot
            result["attack_response"] = push(pi1_wifi, GATEWAY_PORT, attack_slot, archive)
            note("attack_through_gateway", response=result["attack_response"])
            if scenario == "nodelay":
                phase_to("during")           # condition B has no delay problem: the attack is what happens
        if verdict == "real" and scenario == "nodelay":
            note("map_not_opened", message="condition B: nobody opens the map, V3 stays fast")
        elif verdict == "real":
            if map_trigger == "script":
                time.sleep(8)
                pi2.run(f"touch {MAP_FLAG}")  # the map screen opens: V3's background workers start
                note("map_opened", flag=MAP_FLAG, by="script")
                phase_to("during")
            else:
                note("waiting_for_map_click", message="Tap the navigation (map) tile on Pi2's screen; "
                     "that tap opens the map and starts the CPU contention.")
                if map_trigger == "pointer":
                    taps = open_map_by_pointer(
                        lambda: pi2.run(f"sudo -n cat {IVI_RUN}/status.json", check=False).stdout,
                        lambda: (lambda r: r.stdout if r.returncode == 0 else None)(pi2.run(f"cat {MAP_FLAG}", check=False)),
                        lambda: pointer_click_pi2(boards, *MAP_TILE),
                        lead=float(config.get("map_lead", POINTER_LEAD_SECONDS)))   # config "map_lead": a faster run
                    note("map_tapped", taps=taps)
                wait_for_map_click(lambda: (lambda r: r.stdout if r.returncode == 0 else None)(
                    pi2.run(f"cat {MAP_FLAG}", check=False)), 900, 1.0)
                note("map_opened", flag=MAP_FLAG, by=map_trigger)
                phase_to("during")
        if vulnerable:
            # The defence is off: the rollback lands on the attacker's image, so there is no incident to wait for.
            settled = wait_for(lambda: (lambda s: s if s.get("phase") == "stable" else None)(pi2_status(pi2)), 600, 3.0)
            result["vulnerable_outcome"] = {"settled": bool(settled), "status": settled or pi2_status(pi2),
                                            "events": pi2.run(f"sudo grep -c VULNERABLE_MODE_RECOVERY_UNVERIFIED {IVI_ROOT}/events.jsonl 2>/dev/null; true",
                                                              check=False).stdout.strip()}
            note("vulnerable_outcome", settled=bool(settled))
            phase_to("after")
            time.sleep(VULNERABLE_HOLD_SECONDS)  # keep the screen up: this is the picture the user sees if the defence fails
            note("final", status=shown_status(config, pi2_status(pi2)))   # the recorder stops here, before the boards are shut down
            watching["on"] = False
            result["verdict_timeline"] = timeline
            finish_delay_log()
            return result
        done = wait_for(lambda: pi1.run(f"cat {RUNTIME}/result.json 2>/dev/null", check=False).stdout.strip(), 1200, 2.0)
        if not done:
            raise SystemExit("Pi1 produced no result: " + pi1.run(f"tail -8 {RUNTIME}/central.log", check=False).stdout)
        result["pi1"] = json.loads(done)
        phase_to("after")
        note("pi1_response", action=result["pi1"].get("response", {}).get("action"),
             restored=result["pi1"].get("response", {}).get("restored"))
        if attack:
            result["reattack_response"] = push(pi1_wifi, GATEWAY_PORT, attack_slot, archive)
            note("reattack_through_closed_gate", response=result["reattack_response"])
        result["gateway_log"] = [json.loads(line) for line in pi1.run(f"cat {RUNTIME}/gateway.jsonl").stdout.splitlines()]
        result["pi2_final"] = pi2_status(pi2)
        if scenario == "nodelay":
            show_port(pi2, "V2 제시됨 (서명 유효) · 이미 V3 확정 · 버전 정책으로 거부")
            result["old_release_offer"] = offer_old_release(pi1, server_url + "/releases/v2", log)
            note("v2_offered_after_commit", refused=result["old_release_offer"]["refused"])
            result["pi2_final"] = pi2_status(pi2)
        if screen and verdict == "real":
            time.sleep(DRIVE_OFF_VIEW_SECONDS)   # rollback and check are done: the car drives off from 0 (the hold is released)
        elif verdict == "real":
            time.sleep(AFTER_SAMPLE_SECONDS)
        watching["on"] = False
        result["verdict_timeline"] = timeline
        finish_delay_log()
        note("final", status=shown_status(config, result["pi2_final"]))
    finally:
        if vulnerable:
            pi2.write(RUNTIME + "/root-python", f'#!/bin/sh\nexec sudo -n {PY} "$@"\n', "755")
        server.shutdown()
        server.server_close()
        pi2.run("sudo systemctl stop field-maintenance.service 2>/dev/null; true", check=False)
        if screen:
            time.sleep(2.5)  # let the watcher pass on the last gateway entries (the refused re-attack) first
        pi1.run("pkill -f '[c]apstone_ota.central_incident'; true", check=False)
        gateway_stop.set()
        hold_stop.set()                  # the thread frees the car on its way out
        if screen and verdict == "real":
            show_port(pi2, gateway_final_line())
            show_port(pi2, f"정비 포트 {MAINTENANCE_PORT} 닫힘")
        if verdict == "real":
            subprocess.run([*boards["pi3"].ssh, f"[ -d {MONITOR_DIR} ] && tar -C {MONITOR_DIR} -cf - evidence verdict.json monitor.log"],
                           stdout=(output / "pi3-evidence.tar").open("wb"), stderr=subprocess.DEVNULL, check=False, timeout=60)
            stop_real_services(boards)
        (output / "result.json").write_text(json.dumps(result, indent=1, default=str))
    return result


def main(argv=None) -> int:
    sys.stdout.reconfigure(line_buffering=True)  # helpers (the map clicker) watch this log; block buffering hid "waiting_for_map_click"
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["setup", "run", "teardown"])
    parser.add_argument("config", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--verdict", choices=["forced", "real"], default="forced")
    parser.add_argument("--scenario", choices=["delay", "nodelay"], default="delay",
                        help="delay: poster condition A (map opened, rollback, final V2); nodelay: condition B (V3 stays, final V3)")
    parser.add_argument("--no-attack", action="store_true", help="only watch the real detection and the normal rollback")
    parser.add_argument("--screen", action="store_true", help="show the whole cockpit on Pi2's HDMI monitor (needs --verdict real)")
    parser.add_argument("--virtual-screen", action="store_true", help="no monitor: run the cockpit on a private virtual display on Pi2 (implies --screen)")
    parser.add_argument("--map-trigger", choices=["script", "ui", "pointer"], default="script",
                        help="script: touch the flag after the attack; ui: wait for a person to tap the map tile of the cockpit screen; "
                             "pointer: a virtual mouse on Pi2 taps the map tile for you (HDMI monitor, use with --screen)")
    parser.add_argument("--vulnerable", action="store_true",
                        help="DEMO ONLY: Pi2 skips the recovery check, so the attack wins and the V1 screen shows. Needs a manual slot restore afterwards")
    args = parser.parse_args(argv)
    args.screen = args.screen or args.virtual_screen
    if args.screen and args.verdict != "real":
        parser.error("--screen needs --verdict real")
    config, boards = load(args.config)
    if args.command == "setup":
        print(json.dumps(setup(config, boards)))
    elif args.command == "teardown":
        print(json.dumps(teardown(config, boards)))
    else:
        if args.output is None:
            parser.error("run needs --output")
        outcome = run(config, boards, args.output, args.verdict, attack=not args.no_attack, screen=args.screen, virtual_screen=args.virtual_screen,
                       map_trigger=args.map_trigger, vulnerable=args.vulnerable, scenario=args.scenario)
        print(json.dumps({"final": shown_status(config, outcome.get("pi2_final") or {}), "forced_verdict": outcome["forced_verdict"]}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
