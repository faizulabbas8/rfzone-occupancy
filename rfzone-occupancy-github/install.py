#!/usr/bin/env python3
"""One-time setup, the same on Linux, macOS and Windows (needs only Python 3.10+):

    python3 install.py          (Windows:  py install.py   or   python install.py)

It creates a private Python environment here, installs the packages, makes sure the trained model loads (rebuilds it if the packages differ
from the ones it was trained with), starts the system now and registers it to start automatically:
    Linux   systemd user service (starts at boot)      macOS   launchd agent (at login)      Windows   scheduled task (at login)
Then plug in the ESP32 board(s): http://localhost:8000/ . Remove the auto-start:  python3 install.py --uninstall
"""
import getpass, os, subprocess, sys

ROOT = os.path.dirname(os.path.abspath(__file__))
OS = sys.platform
WIN = OS.startswith("win")
VPY = os.path.join(ROOT, ".venv", "Scripts" if WIN else "bin", "python.exe" if WIN else "python")
SERVER = os.path.join(ROOT, "step1_data_collection", "webapp", "server.py")


def sh(*cmd, check=True, quiet=False):
    r = subprocess.run(cmd, cwd=ROOT, capture_output=quiet, text=True)
    if check and r.returncode:
        raise SystemExit(f"command failed: {' '.join(cmd)}\n{(r.stdout or '') + (r.stderr or '')}")
    return r


def need_python():
    if sys.version_info < (3, 10):
        hint = {"darwin": "Mac: install Homebrew (brew.sh), then  brew install python@3.12  and run  python3.12 install.py",
                "win32": "Windows: install Python from python.org (tick 'Add python.exe to PATH'), then run  py install.py"}.get(
            OS, "Ubuntu/Debian: sudo apt install python3 python3-venv   then  python3 install.py")
        raise SystemExit(f"Python 3.10 or newer is needed (this is {sys.version.split()[0]}).\n{hint}")


def install_packages():
    print("== creating the environment and installing packages (a few minutes the first time)")
    if not os.path.exists(VPY):
        r = sh(sys.executable, "-m", "venv", os.path.join(ROOT, ".venv"), check=False, quiet=True)
        if r.returncode:
            raise SystemExit("could not create a virtual environment.\nLinux: sudo apt install python3-venv\n" + r.stderr)
    sh(VPY, "-m", "pip", "install", "--quiet", "--upgrade", "pip", quiet=True)
    # exact versions first (the trained model matches them); if there is no build for this computer, any recent version
    if sh(VPY, "-m", "pip", "install", "--quiet", "-r", "requirements.txt", check=False, quiet=True).returncode:
        print("   exact versions not available for this computer: using the newest compatible ones")
        sh(VPY, "-m", "pip", "install", "--quiet", "-r", "requirements-flex.txt")


def check_model():
    code = ("import warnings,joblib,sys\n"
            "with warnings.catch_warnings(record=True) as w:\n"
            "    warnings.simplefilter('always'); joblib.load('data/models/model.joblib')\n"
            "sys.exit(1 if w else 0)")
    if not os.path.exists(os.path.join(ROOT, "data", "models", "model.joblib")):
        print("== no trained model found: building the 0-8 people base model (downloads about 90 MB of public data)"); rebuild()
    elif subprocess.run([VPY, "-W", "ignore", "-c", code], cwd=ROOT, capture_output=True).returncode:
        print("== the installed packages differ from the ones the model was trained with: rebuilding the base model (about 5 minutes)"); rebuild()


def rebuild():
    r = sh(VPY, "step3_model_training_and_dashboard/build_combined_model.py", "--datasets", "radiopoints", "--files", "", "--no-zones",
           "--slot", "base_0_8", "--source", "0-8 people base model (public RadioPoints, 3 rooms, Intel 5300)", check=False)
    if r.returncode:
        print("   could not rebuild now (no internet?). Open the Training page later and use Advanced > rebuild the base model.")


# ---------------- start automatically ----------------
def linux():
    global RELOGIN
    try:
        import grp
        mine = {grp.getgrgid(i).gr_name for i in os.getgroups()}
        for g in ("dialout", "uucp"):                                 # the group that owns the serial ports (Debian/Ubuntu, Arch)
            if g not in mine and any(x.gr_name == g for x in grp.getgrall()):
                print(f"== adding you to the '{g}' group so the board can be read (asks for your password once)")
                if sh("sudo", "usermod", "-aG", g, getpass.getuser(), check=False).returncode == 0:
                    RELOGIN = True
    except Exception:
        pass
    d = os.path.expanduser("~/.config/systemd/user"); os.makedirs(d, exist_ok=True)
    open(os.path.join(d, "rfzone.service"), "w").write(f"""[Unit]
Description=RF-Zone occupancy server (ESP32 capture + web app on port 8000)
After=network-online.target
[Service]
WorkingDirectory={ROOT}
ExecStart={VPY} -u {SERVER}
Restart=on-failure
RestartSec=5
[Install]
WantedBy=default.target
""")
    sh("systemctl", "--user", "daemon-reload", check=False)
    sh("systemctl", "--user", "enable", "rfzone.service", check=False, quiet=True)
    if sh("loginctl", "enable-linger", getpass.getuser(), check=False, quiet=True).returncode:
        sh("sudo", "loginctl", "enable-linger", getpass.getuser(), check=False)
    if RELOGIN:
        print("NOTE: log out and in once (new serial-port permission). After that it starts by itself.")
    else:
        sh("systemctl", "--user", "restart", "rfzone.service", check=False)
    print("Log: journalctl --user -u rfzone -f      Stop: systemctl --user disable --now rfzone")


def mac():
    p = os.path.expanduser("~/Library/LaunchAgents/com.rfzone.plist"); os.makedirs(os.path.dirname(p), exist_ok=True)
    open(p, "w").write(f"""<?xml version="1.0" encoding="UTF-8"?><!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict><key>Label</key><string>com.rfzone</string>
<key>ProgramArguments</key><array><string>{VPY}</string><string>-u</string><string>{SERVER}</string></array>
<key>WorkingDirectory</key><string>{ROOT}</string><key>RunAtLoad</key><true/><key>KeepAlive</key><true/>
<key>StandardOutPath</key><string>/tmp/rfzone.log</string><key>StandardErrorPath</key><string>/tmp/rfzone.log</string></dict></plist>
""")
    sh("launchctl", "unload", p, check=False, quiet=True); sh("launchctl", "load", p)
    print(f"Log: /tmp/rfzone.log      Stop: launchctl unload {p}")


def windows():
    pyw = VPY[:-len("python.exe")] + "pythonw.exe"                     # no console window
    sh("schtasks", "/Create", "/F", "/TN", "RFZone", "/SC", "ONLOGON", "/TR", f'"{pyw}" -u "{SERVER}"', quiet=True)
    sh("schtasks", "/Run", "/TN", "RFZone", check=False, quiet=True)
    sh("netsh", "advfirewall", "firewall", "add", "rule", "name=RFZone", "dir=in", "action=allow", "protocol=TCP", "localport=8000",
       check=False, quiet=True)                                       # needs admin: only for opening the dashboard from other devices
    print("If no COM port appears when you plug the board in, install the CP210x or CH340 USB driver.\nStop: schtasks /Delete /TN RFZone /F")


def uninstall():
    if WIN:
        sh("schtasks", "/Delete", "/TN", "RFZone", "/F", check=False)
    elif OS == "darwin":
        p = os.path.expanduser("~/Library/LaunchAgents/com.rfzone.plist"); sh("launchctl", "unload", p, check=False); os.path.exists(p) and os.remove(p)
    else:
        sh("systemctl", "--user", "disable", "--now", "rfzone.service", check=False)
    print("auto-start removed")


RELOGIN = False
if __name__ == "__main__":
    os.chdir(ROOT)
    if "--uninstall" in sys.argv:
        uninstall(); raise SystemExit(0)
    need_python(); install_packages(); check_model()
    print("== starting")
    (windows if WIN else mac if OS == "darwin" else linux)()
    print("\nDone. Dashboard: http://localhost:8000/   (also http://<this-computer's-IP>:8000/ from phone or other devices)")
    print("Plug in the ESP32 board(s): they are detected automatically. New place? Training page > Sensor Wi-Fi, then Calibrate empty room.")
