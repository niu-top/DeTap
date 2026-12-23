"""Start the bundled, per-user Windows edition."""
import ctypes
import msvcrt
import os
from pathlib import Path
import sys
import time
import traceback
from urllib.request import urlopen
import webbrowser


def data_directory():
    return Path(os.environ.get("DETAP_DATA_DIR", Path(os.environ["LOCALAPPDATA"]) / "DeTap"))


def main():
    package = Path(__file__).resolve().parents[1]
    profile = data_directory()
    profile.mkdir(parents=True, exist_ok=True)
    port = int(os.environ.get("DETAP_DESKTOP_PORT", "18771"))
    url = f"http://127.0.0.1:{port}/"
    native = os.environ.get("DETAP_NATIVE_WINDOW") == "1"
    lock_name = f"instance-{port}.lock" if native else "instance.lock"
    with (profile / lock_name).open("a+b") as instance:
        instance.seek(0)
        try:
            msvcrt.locking(instance.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            if native:
                return
            for _ in range(40):
                try:
                    with urlopen(url, timeout=1):
                        webbrowser.open(url)
                    return
                except OSError:
                    time.sleep(0.25)
            raise RuntimeError("DeTap is already starting. Check desktop.log.")

        os.environ["DETAP_DESKTOP"] = "1"
        os.environ["DETAP_SONGS_DIR"] = str(profile / "songs")
        os.environ["TORCH_HOME"] = str(package / "models" / "torch")
        os.environ["NUMBA_CACHE_DIR"] = str(profile / "numba")
        os.environ["PATH"] = str(package / "tools") + os.pathsep + os.environ.get("PATH", "")
        sys.argv[1:] = ["--host", "127.0.0.1", "--port", str(port)]
        from server import main as run_server
        run_server(desktop=not native)


if __name__ == "__main__":
    log_path = data_directory() / "desktop.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("a", encoding="utf-8", buffering=1) as log:
        sys.stdout = sys.stderr = log
        try:
            main()
        except Exception:
            traceback.print_exc()
            ctypes.windll.user32.MessageBoxW(None, f"DeTap 启动失败。日志位于：\n{log_path}", "DeTap", 16)
