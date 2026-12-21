"""Build the Ubuntu package from runtime assets, excluding user datasets."""

from pathlib import Path
import shutil
import subprocess
import tempfile


ROOT = Path(__file__).resolve().parents[1]
VERSION = '0.1.0-9'


def runtime_files() -> set[Path]:
    """Collect only application code and distributable assets, including new runtime modules."""
    paths = ['Dockerfile', 'docker-compose.yml', 'requirements*.txt', 'salabret*.py',
             'salabret-web.yaml', 'config.yaml', 'modules', 'salabret_*',
             'scripts', 'res/brand', 'res/catalogs', 'README.md', 'THIRD_PARTY_NOTICES.md']
    tracked = subprocess.check_output(['git', 'ls-files', '-z', '--', *paths], cwd=ROOT)
    files = {Path(p.decode()) for p in tracked.split(b'\0') if p}
    for package in ('salabret_web', 'salabret_review', 'salabret_masks', 'salabret_pipeline', 'scripts/commands', 'modules/langsam'):
        files.update(p.relative_to(ROOT) for p in (ROOT / package).rglob('*.py') if p.is_file() and not p.is_symlink())
    for directory in ('salabret_web/static', 'salabret_review/static', 'salabret_pipeline/qa'):
        files.update(p.relative_to(ROOT) for p in (ROOT / directory).rglob('*') if p.is_file() and not p.is_symlink()
                     and p.suffix in {'.html', '.css', '.js', '.mjs', '.svg', '.json'})
    files.update(map(Path, ('scripts/desktop.py', 'compose.desktop.yaml', 'compose.desktop-gpu.yaml', 'salabret_provenance.py',
                             'docs/web-ui.md', 'docs/local-mask-trial.md', 'res/maps/icgc-orto-wms.yaml',
                            'res/samples/preparacio/punts.geojson', 'res/samples/preparacio/unitats.geojson',
                            'res/samples/preparacio/mosaic.vrt', 'res/samples/preparacio/graella.asc',
                            'res/brand/salabret-dock.svg', 'res/brand/generated/salabret-128.png')))
    return files


def build() -> Path:
    """Stage the application and its Docker recipe and build a root-owned deb."""
    arch = subprocess.check_output(['dpkg', '--print-architecture'], text=True).strip()
    out = ROOT / 'dist' / f'salabret_{VERSION}_{arch}.deb'
    out.parent.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory() as temp:
        stage = Path(temp)
        app = stage / 'usr/lib/salabret'
        for name in sorted(runtime_files()):
            target = app / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / name, target)
        (app / 'res/data').mkdir()
        native = app / 'dist/native/salabret-window'
        native.parent.mkdir(parents=True)
        shutil.copy2(ROOT / 'dist/native/salabret-window', native)
        desktop = stage / 'usr/share/applications/salabret.desktop'
        desktop.parent.mkdir(parents=True)
        desktop.write_text('[Desktop Entry]\nType=Application\nName=Salabret\nExec=salabret\n'
                           'Icon=/usr/lib/salabret/res/brand/generated/salabret-128.png\nStartupWMClass=salabret\nTerminal=false\n'
                           'Categories=Science;Geography;\n')
        cli = stage / 'usr/bin/salabret'
        cli.parent.mkdir()
        cli.write_text('#!/bin/sh\nexec /usr/bin/python3 /usr/lib/salabret/scripts/desktop.py "$@"\n')
        cli.chmod(0o755)
        meta = stage / 'DEBIAN'
        meta.mkdir()
        (meta / 'control').write_text(
            f'Package: salabret\nVersion: {VERSION}\nArchitecture: {arch}\nSection: science\n'
            'Priority: optional\nMaintainer: Salabret project <benizar@users.noreply.github.com>\n'
            'Depends: python3, libwebkit2gtk-4.1-0, docker.io | docker-ce, docker-compose-v2 (>= 2.30) | '
            'docker-compose-plugin (>= 2.30), docker-buildx | docker-buildx-plugin\n'
            'Description: Desktop launcher for seed-guided geospatial segmentation\n')
        subprocess.run(['dpkg-deb', '--root-owner-group', '--build', str(stage), str(out)], check=True)
    return out


if __name__ == '__main__':
    print(build())
