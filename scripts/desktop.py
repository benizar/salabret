"""Install or launch the local Ubuntu desktop entry for Salabret."""

import argparse
import hashlib
import shutil
import os
import re
from pathlib import Path
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]


def check_runtime() -> None:
    """Check the actual client, Compose feature level, builder and daemon access."""
    try:
        version = subprocess.check_output(['docker', 'compose', 'version', '--short'], text=True)
        match = re.match(r'v?(\d+)\.(\d+)', version.strip())
        if not match or tuple(map(int, match.groups())) < (2, 30):
            raise SystemExit('Salabret necessita Docker Compose 2.30 o posterior.')
        subprocess.run(['docker', 'buildx', 'version'], check=True)
        subprocess.run(['docker', 'info', '--format', '{{.ServerVersion}}'], check=True)
    except (FileNotFoundError, subprocess.CalledProcessError) as exc:
        raise SystemExit('Comprova Docker, Compose, Buildx i els permisos per accedir al servei Docker.') from exc


def desktop_arg(value: str) -> str:
    """Quote an Exec argument for the freedesktop desktop-entry grammar."""
    value = value.replace('%', '%%')
    for char in ('\\', '"', '$', '`'):
        value = value.replace(char, '\\' + char)
    return '"' + value.replace('\\', '\\\\') + '"'


def main() -> None:
    """Install a per-user launcher, or start the CPU web service and open it."""
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_mutually_exclusive_group()
    for action in ('install', 'uninstall', 'check', 'stop'):
        actions.add_argument('--' + action, action='store_true')
    actions.add_argument('--gpu', action='store_true', help='Expose the NVIDIA GPU to the desktop backend (requires NVIDIA Container Toolkit).')
    args = parser.parse_args()
    data = Path(os.environ.get('XDG_DATA_HOME') or Path.home() / '.local/share')
    dest = data / 'applications' / 'salabret.desktop'
    icons = data / 'salabret/launcher-icons'
    if args.uninstall:
        dest.unlink(missing_ok=True)
        for icon in icons.glob('salabret-*.png'):
            icon.unlink()
        return
    if args.install:
        dest.parent.mkdir(parents=True, exist_ok=True)
        source = ROOT / 'res/brand/generated/salabret-128.png'
        icons.mkdir(parents=True, exist_ok=True)
        icon = icons / f'salabret-{hashlib.sha256(source.read_bytes()).hexdigest()[:16]}.png'
        shutil.copyfile(source, icon)
        dest.write_text('[Desktop Entry]\nType=Application\nName=Salabret\n'
                        f'Exec={desktop_arg(sys.executable)} {desktop_arg(str(Path(__file__).resolve()))}\n'
                        f'Icon={icon}\nStartupWMClass=salabret\nTerminal=false\nCategories=Science;Geography;\n',
                        encoding='utf-8')
        print(dest)
        return
    env = os.environ.copy()
    check_runtime()
    if args.check:
        print('Entorn Docker preparat.')
        return
    env.update(LOCAL_UID=str(os.getuid()), LOCAL_GID=str(os.getgid()))
    for key, default in [('SALABRET_PROJECTS_DIR', Path.home() / 'Salabret/projects'),
                         ('SALABRET_STATE_DIR', data / 'salabret/runtime')]:
        directory = Path(env.get(key) or default).expanduser().resolve()
        directory.mkdir(parents=True, exist_ok=True)
        env[key] = str(directory)
    env['SALABRET_PORT'] = env.get('SALABRET_DESKTOP_PORT', '8010')
    env['SALABRET_BIND_HOST'] = '127.0.0.1'
    compose = ['docker', 'compose', '-p', 'salabret-desktop', '-f', 'docker-compose.yml',
               '-f', 'compose.desktop.yaml']
    if args.gpu:
        compose.extend(['-f', 'compose.desktop-gpu.yaml'])
    if args.stop:
        subprocess.run(compose + ['down'], cwd=ROOT, env=env, check=True)
        return
    subprocess.run(compose + ['up', '--build', '--detach', '--wait', 'web'],
                   cwd=ROOT, env=env, check=True)
    url = f"http://127.0.0.1:{env['SALABRET_PORT']}"
    print(url, flush=True)
    native = ROOT / 'dist/native/salabret-window'
    if not native.is_file():
        raise SystemExit('Falta la finestra Tauri. Executa make native-window o reinstal·la el paquet.')
    # Native GTK normally sees the session preference; also pass it to the
    # web chrome on WebKit versions that report only a light media query.
    if shutil.which('gsettings'):
        value = subprocess.run(['gsettings','get','org.gnome.desktop.interface','color-scheme'], capture_output=True, text=True)
        if value.returncode == 0:
            env['SALABRET_COLOR_SCHEME'] = value.stdout.strip().strip("'")
    os.execve(native, [str(native), env['SALABRET_PORT']], env)


if __name__ == '__main__':
    main()
