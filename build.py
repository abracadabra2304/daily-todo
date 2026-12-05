"""
Собирает daily. в отдельную программу.

    python build.py

Windows → dist/daily.exe      macOS → dist/daily.app      Linux → dist/daily
Файлы daily.py, daily.ico, daily.png должны лежать рядом с этим скриптом.
"""
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def run(*args):
    print("→", " ".join(args))
    subprocess.check_call(args, cwd=HERE)


def main():
    run(sys.executable, "-m", "pip", "install", "--upgrade", "pywebview", "pyinstaller", "pillow")

    icon = HERE / ("daily.ico" if sys.platform.startswith("win") else "daily.png")
    args = [sys.executable, "-m", "PyInstaller", "daily.py",
            "--name", "daily", "--windowed", "--noconfirm", "--clean"]
    if sys.platform != "darwin":
        args.append("--onefile")  # на macOS собираем обычный .app
    if icon.exists():
        args += ["--icon", str(icon)]
    run(*args)

    out = {"win32": "dist\\daily.exe", "darwin": "dist/daily.app"}.get(sys.platform, "dist/daily")
    print(f"\nГотово: {HERE / out}")
    if sys.platform.startswith("win"):
        print("Перетащите daily.exe куда удобно и закрепите на панели задач / создайте ярлык.")
    elif sys.platform == "darwin":
        print("Перетащите daily.app в папку «Программы».")


if __name__ == "__main__":
    main()
