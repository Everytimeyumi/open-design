#!/usr/bin/env python3
"""Package an Electron release payload as a native desktop installer."""
import argparse
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
SUFFIXES = {'darwin-arm64': '.dmg', 'darwin-amd64': '.dmg',
            'windows-amd64': '-setup.exe', 'linux-amd64': '.deb'}
DEFAULT_PAYLOADS = {
    'darwin-arm64': ROOT / 'desktop/release/mac-arm64/openDesign.app',
    'darwin-amd64': ROOT / 'desktop/release/mac-amd64/openDesign.app',
    'windows-amd64': ROOT / 'desktop/release/win-unpacked',
    'linux-amd64': ROOT / 'desktop/release/linux-unpacked/openDesign-linux',
}


def installer_name(version, platform):
    return f'openDesign-{version}-{platform}{SUFFIXES[platform]}'


def executable_path(payload, platform):
    if platform.startswith('darwin-'):
        return payload / 'Contents/MacOS/openDesign'
    if platform == 'windows-amd64':
        return payload / 'openDesign.exe'
    return payload / 'openDesign'


def validate_payload(payload, platform):
    expected_name = ('openDesign.app' if platform.startswith('darwin-') else
                     'openDesign-linux' if platform == 'linux-amd64' else None)
    if expected_name is not None and payload.name != expected_name:
        raise ValueError(f'Electron payload must be named {expected_name}')
    exe = executable_path(payload, platform)
    resources = payload / ('Contents/Resources' if platform.startswith('darwin-') else 'resources')
    runtime = resources / 'python-runtime'
    web = resources / 'web'
    launcher = runtime / ('sidecar-python.cmd' if platform == 'windows-amd64' else 'sidecar-python')
    if not exe.is_file():
        raise ValueError('Electron release payload executable is missing')
    if not runtime.is_dir() or not launcher.is_file():
        raise ValueError('Electron release payload Python runtime is missing')
    if not web.is_dir() or not (web / 'index.html').is_file():
        raise ValueError('Electron release payload web resources are missing')
    return exe


def package(version, platform, payload, output, *, maintainer=None):
    if not re.fullmatch(r'v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)', version):
        raise ValueError('Installers require a stable repository version')
    payload, output = payload.resolve(), output.resolve()
    validate_payload(payload, platform)
    output.parent.mkdir(parents=True, exist_ok=True)
    if platform.startswith('darwin-'):
        subprocess.run(['codesign', '--verify', '--deep', '--strict', str(payload)], check=True)
        with tempfile.TemporaryDirectory(prefix='opendesign-dmg-') as directory:
            stage = Path(directory) / 'image'
            stage.mkdir()
            subprocess.run(['ditto', str(payload), str(stage / 'openDesign.app')], check=True)
            (stage / 'Applications').symlink_to('/Applications')
            (stage / 'Installation.txt').write_text(
                'openDesign\n\nDrag openDesign.app to Applications to install.\n', encoding='utf-8')
            subprocess.run(['hdiutil', 'create', '-volname', 'openDesign', '-srcfolder', str(stage),
                            '-fs', 'HFS+', '-nospotlight', '-format', 'UDZO', '-verbose', '-ov', str(output)], check=True)
    elif platform == 'windows-amd64':
        compiler = shutil.which('makensis') or r'C:\Program Files (x86)\NSIS\makensis.exe'
        if not Path(compiler).is_file() and not shutil.which(compiler):
            raise ValueError('NSIS makensis is required to package the Windows installer')
        with tempfile.TemporaryDirectory(prefix='opendesign-nsis-') as directory:
            manifest = Path(directory) / 'installed-root-files.txt'
            manifest.write_text(''.join(path.name + '\n' for path in sorted(payload.iterdir()) if path.is_file()), encoding='utf-8')
            subprocess.run([compiler, '-INPUTCHARSET', 'UTF8', f'-DPAYLOAD={payload}', f'-DOUTPUT={output}',
                            f'-DROOTFILES={manifest}', f'-DVERSION={version[1:]}',
                            str(ROOT / 'scripts/installers/windows.nsi')], check=True)
    else:
        if not maintainer or not re.fullmatch(r'[^<>\r\n]+ <[^<>\s@]+@[^<>\s@]+>', maintainer):
            raise ValueError('Linux packaging requires an explicit --maintainer in Name <email> form')
        with tempfile.TemporaryDirectory(prefix='opendesign-deb-') as directory:
            stage = Path(directory)
            bundle = stage / 'opt/opendesign/openDesign-linux'
            shutil.copytree(payload, bundle, symlinks=True)
            (bundle / '.package-managed').write_text('deb\n')
            control = stage / 'DEBIAN'
            control.mkdir()
            (control / 'control').write_text(
                f'Package: opendesign\nVersion: {version[1:]}\nArchitecture: amd64\n'
                f'Maintainer: {maintainer}\nSection: graphics\nPriority: optional\n'
                'Depends: libgtk-3-0t64, libwebkit2gtk-4.1-0, gstreamer1.0-plugins-good, '
                'gstreamer1.0-plugins-bad, gstreamer1.0-libav, ffmpeg, fonts-noto-cjk\n'
                'Description: openDesign creative workspace (Ubuntu 24.04)\n')
            applications = stage / 'usr/share/applications'
            applications.mkdir(parents=True)
            (applications / 'opendesign.desktop').write_text(
                '[Desktop Entry]\nType=Application\nName=openDesign\n'
                'Exec=/opt/opendesign/openDesign-linux/openDesign %u\nIcon=opendesign\n'
                'MimeType=x-scheme-handler/opendesign;\nTerminal=false\n'
                'Categories=Graphics;AudioVideo;\nStartupWMClass=openDesign\n')
            icons = stage / 'usr/share/pixmaps'
            icons.mkdir(parents=True)
            shutil.copy2(ROOT / 'assets/app-icon.png', icons / 'opendesign.png')
            # copytree keeps build modes, including Electron and bundled Python executables.
            for path in stage.rglob('*'):
                if path.is_dir():
                    path.chmod(0o755)
            subprocess.run(['dpkg-deb', '--root-owner-group', '--build', str(stage), str(output)], check=True)
    print(output)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--version', default=(ROOT / 'VERSION').read_text().strip())
    parser.add_argument('--platform', choices=SUFFIXES, required=True)
    parser.add_argument('--input', type=Path)
    parser.add_argument('--output-dir', type=Path, default=ROOT / 'dist')
    parser.add_argument('--maintainer', default=os_environ_maintainer(),
                        help='Required for Linux: real Debian maintainer in Name <email> form')
    args = parser.parse_args()
    package(args.version, args.platform, args.input or DEFAULT_PAYLOADS[args.platform],
            args.output_dir / installer_name(args.version, args.platform), maintainer=args.maintainer)


def os_environ_maintainer():
    import os
    return os.environ.get('OPENDESIGN_DEB_MAINTAINER', '').strip()


if __name__ == '__main__':
    main()
