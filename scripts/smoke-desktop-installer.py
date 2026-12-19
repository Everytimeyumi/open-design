#!/usr/bin/env python3
"""CI-only Electron installer lifecycle with isolated local data and IndexedDB."""
import argparse
from contextlib import closing, ExitStack
import errno
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import socket
import sqlite3
import subprocess
import tempfile
import time
import urllib.request

_packager_spec = importlib.util.spec_from_file_location(
    'installer_packager', Path(__file__).with_name('package-desktop-installer.py'))
packager = importlib.util.module_from_spec(_packager_spec)
_packager_spec.loader.exec_module(packager)

CDP_SCRIPT = r"""
const port = process.argv[1];
const expression = process.argv[2];
const ws = new WebSocket(`ws://127.0.0.1:${port}/devtools/page/${process.argv[3]}`);
const timer = setTimeout(() => { console.error('CDP evaluation timed out'); process.exit(1); }, 15000);
ws.onerror = () => { console.error('CDP connection failed'); process.exit(1); };
ws.onopen = () => ws.send(JSON.stringify({id: 1, method: 'Runtime.evaluate', params: {
  expression, awaitPromise: true, returnByValue: true
}}));
ws.onmessage = event => {
  const message = JSON.parse(event.data);
  if (message.id !== 1) return;
  clearTimeout(timer);
  if (message.error || message.result?.exceptionDetails || message.result?.result?.subtype === 'error') {
    console.error('CDP evaluation failed');
    process.exit(1);
  }
  console.log(JSON.stringify(message.result.result.value ?? null));
  ws.close();
};
"""
CACHE_WRITE = """new Promise((resolve, reject) => {
  const request = indexedDB.open('opendesign-assistant-input', 1);
  request.onupgradeneeded = () => request.result.createObjectStore('drafts');
  request.onerror = () => reject(request.error);
  request.onsuccess = () => {
    const db = request.result;
    const transaction = db.transaction('drafts', 'readwrite');
    transaction.objectStore('drafts').put('preserve installer draft', 'installer-smoke-sentinel');
    transaction.oncomplete = () => { db.close(); resolve(true); };
    transaction.onerror = () => { db.close(); reject(transaction.error); };
  };
})"""
CACHE_READ = """new Promise((resolve, reject) => {
  const request = indexedDB.open('opendesign-assistant-input', 1);
  request.onerror = () => reject(request.error);
  request.onsuccess = () => {
    const db = request.result;
    const transaction = db.transaction('drafts', 'readonly');
    const read = transaction.objectStore('drafts').get('installer-smoke-sentinel');
    read.onsuccess = () => resolve(read.result === 'preserve installer draft');
    read.onerror = () => reject(read.error);
    transaction.oncomplete = () => db.close();
  };
})"""
RUNTIME_CONFIG = "fetch('/__desktop/runtime-config', {cache: 'no-store'}).then(response => response.json())"


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def cleanup_process(process):
    if process.poll() is not None:
        return
    if os.name == 'nt':
        subprocess.run(['taskkill', '/F', '/T', '/PID', str(process.pid)],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    else:
        process.terminate()
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=10)


def local_opener():
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def debugging_page(port):
    with local_opener().open(f'http://127.0.0.1:{port}/json/list', timeout=2) as response:
        pages = json.load(response)
    for page in pages:
        if page.get('type') == 'page' and page.get('url', '').startswith('opendesign://app/'):
            return page['webSocketDebuggerUrl']
    raise RuntimeError('Electron shell page is not available')


def cdp_evaluate(port, expression):
    page = debugging_page(port)
    page_id = page.rsplit('/', 1)[-1]
    result = subprocess.run(['node', '-e', CDP_SCRIPT, str(port), expression, page_id],
                            capture_output=True, text=True, timeout=20)
    if result.returncode:
        raise RuntimeError('Electron DevTools evaluation failed')
    return json.loads(result.stdout)


def launch(exe, env, data, profile, log_path, cleanup):
    with socket.socket() as listener:
        listener.bind(('127.0.0.1', 0))
        port = listener.getsockname()[1]
    command = [str(exe), f'--data-dir={data.resolve()}', f'--user-data-dir={profile.resolve()}',
               f'--remote-debugging-port={port}', '--no-first-run', '--disable-background-networking',
               '--disable-component-update', '--disable-default-apps', '--disable-sync',
               '--no-default-browser-check', '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1',
               '--proxy-server=http://127.0.0.1:9', '--proxy-bypass-list=127.0.0.1;localhost;[::1]']
    with log_path.open('w') as log:
        process = subprocess.Popen(command, env=env, stdout=log, stderr=log)
    cleanup.callback(cleanup_process, process)
    process.debug_port = port
    try:
        deadline = time.monotonic() + 90
        while time.monotonic() < deadline:
            try:
                config = cdp_evaluate(port, RUNTIME_CONFIG)
                if isinstance(config, dict) and config.get('state') == 'failed':
                    raise RuntimeError('Electron startup failed: ' + str(config.get('reason', 'unknown')))
                if (isinstance(config, dict) and config.get('state') == 'ready'
                        and config.get('dataDir') == str(data.resolve())
                        and str(config.get('baseURL', '')).startswith('http://127.0.0.1:')
                        and config.get('launchToken')
                        and (data / 'open_ai_canvas.db').is_file()):
                    return process
            except (OSError, ValueError, subprocess.SubprocessError):
                pass
            if process.poll() is not None:
                raise RuntimeError('Electron exited: ' + log_path.read_text(errors='replace')[-3000:])
            time.sleep(.5)
        raise RuntimeError('Installed Electron shell and Python sidecar did not become ready')
    except BaseException:
        stop(process)
        raise


def stop(process):
    if os.name == 'nt' and process.poll() is None:
        subprocess.run(['powershell', '-NoProfile', '-Command',
                        f'$p=Get-Process -Id {process.pid} -ErrorAction SilentlyContinue; if ($p) {{ $p.CloseMainWindow() | Out-Null }}'],
                       check=False, timeout=30)
    else:
        process.terminate()
    try:
        process.wait(timeout=15)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=10)
    deadline = time.monotonic() + 30
    opener = local_opener()
    last_result = 'no inspection'
    while time.monotonic() < deadline:
        try:
            opener.open(f'http://127.0.0.1:{process.debug_port}/json/list', timeout=5).close()
            last_result = 'debug endpoint still responds'
        except OSError as error:
            last_result = repr(error)
            reason = getattr(error, 'reason', error)
            if isinstance(reason, OSError) and (reason.errno in (errno.ECONNREFUSED, 10061)
                                               or getattr(reason, 'winerror', None) == 10061):
                return
        time.sleep(.5)
    raise RuntimeError('Old Electron debug endpoint remained running; cannot verify a fresh startup: ' + last_result)


def probe_cache(process, operation):
    expression = CACHE_WRITE if operation == 'write' else CACHE_READ
    if cdp_evaluate(process.debug_port, expression) is not True:
        raise RuntimeError(f'Electron IndexedDB {operation} probe failed')


def windows_custom_install_dir(installer, root):
    import winreg
    key = r'Software\Microsoft\Windows\CurrentVersion\Uninstall\openDesign'
    custom = root / 'Custom'
    installed = custom / 'openDesign'

    def install_location():
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as handle:
            return winreg.QueryValueEx(handle, 'InstallLocation')[0]

    def run(*args):
        # NSIS /D= must be the last, unquoted parameter even when the path has spaces.
        return subprocess.run(f'"{installer}" ' + ' '.join(args), timeout=180)

    result = run('/S', '/D=' + str(custom))
    assert result.returncode == 0, f'chosen-location install failed with {result.returncode}'
    assert (installed / 'openDesign.exe').is_file()
    assert (installed / '.installed-root-files.txt').is_file()
    assert install_location() == str(installed), install_location()

    # An upgrade without /D must reuse the registered location.
    result = run('/S')
    assert result.returncode == 0, f'upgrade without /D failed with {result.returncode}'
    assert (installed / 'openDesign.exe').is_file()
    assert install_location() == str(installed), install_location()

    # Choosing a folder that already holds other files installs into its own
    # openDesign subfolder and leaves those files alone.
    apps = root / 'Apps'
    apps.mkdir()
    (apps / 'other.txt').write_bytes(b'other app')
    result = run('/S', '/D=' + str(apps))
    assert result.returncode == 0, f'install under a shared folder failed with {result.returncode}'
    assert (apps / 'openDesign' / 'openDesign.exe').is_file()
    assert (apps / 'other.txt').read_bytes() == b'other app'
    assert install_location() == str(apps / 'openDesign'), install_location()
    assert not (installed / 'openDesign.exe').exists(), 'moving the install left the old executable behind'
    assert not (installed / 'Uninstall.exe').exists(), 'moving the install left a stale uninstaller behind'
    subprocess.run([str(apps / 'openDesign' / 'Uninstall.exe'), '/S'], check=True, timeout=90)
    deadline = time.monotonic() + 90
    while (apps / 'openDesign').exists() and time.monotonic() < deadline:
        time.sleep(.5)
    assert not (apps / 'openDesign').exists(), 'uninstall under a shared folder left files behind'
    assert (apps / 'other.txt').read_bytes() == b'other app'
    result = run('/S', '/D=' + str(custom))
    assert result.returncode == 0, f'reinstall into the chosen folder failed with {result.returncode}'

    # A portable openDesign folder can be upgraded in place while keeping unknown user files.
    portable_dir = root / 'PortableUpgrade' / 'openDesign'
    portable_dir.mkdir(parents=True)
    (portable_dir / 'openDesign.exe').write_bytes(b'old portable exe')
    (portable_dir / 'user-note.txt').write_bytes(b'keep user note')
    result = run('/S', '/D=' + str(portable_dir))
    assert result.returncode == 0, f'portable folder upgrade failed with {result.returncode}'
    assert (portable_dir / '.installed-root-files.txt').is_file()
    assert (portable_dir / 'user-note.txt').read_bytes() == b'keep user note'
    assert install_location() == str(portable_dir), install_location()
    result = run('/S', '/D=' + str(custom))
    assert result.returncode == 0, f'reinstall into the chosen folder failed with {result.returncode}'
    assert not (portable_dir / 'openDesign.exe').exists(), 'moving from portable upgrade left old executable behind'
    assert (portable_dir / 'user-note.txt').read_bytes() == b'keep user note'

    # A non-empty foreign folder must be refused without touching its files.
    foreign = root / 'Foreign' / 'openDesign'
    foreign.mkdir(parents=True)
    (foreign / 'keep.txt').write_bytes(b'keep foreign file')
    result = run('/S', '/D=' + str(foreign))
    assert result.returncode != 0, 'installer accepted a non-empty foreign folder'
    assert sorted(p.name for p in foreign.iterdir()) == ['keep.txt']
    assert (foreign / 'keep.txt').read_bytes() == b'keep foreign file'
    assert install_location() == str(installed), 'refused install changed the registered location'

    subprocess.run([str(installed / 'Uninstall.exe'), '/S'], check=True, timeout=90)
    deadline = time.monotonic() + 90
    while installed.exists() and time.monotonic() < deadline:
        time.sleep(.5)
    assert not installed.exists(), 'chosen-location uninstall left files behind'
    try:
        install_location()
    except FileNotFoundError:
        pass
    else:
        raise AssertionError('uninstall left the openDesign registry key')
    print('PASS: chosen install folder, upgrade reuse, portable upgrade, foreign-folder refusal and custom uninstall')


def verify_data(data):
    with closing(sqlite3.connect(data / 'open_ai_canvas.db')) as db:
        assert db.execute("SELECT name,revision FROM projects WHERE id='installer-project'").fetchone() == ('Keep my project', 7)
        assert db.execute("SELECT value_json FROM system_settings WHERE key='installer-setting'").fetchone() == ('{"preserve":true}',)
    for name in ['assets/original.png', 'drafts/unsaved.json']:
        assert (data / name).read_bytes() == b'preserve installer data'


def concurrent_windows_install(installer, installed):
    import ctypes
    from ctypes import wintypes
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
    kernel.CreateMutexW.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel.CreateMutexW(None, False, r'Local\openDesign.Installation')
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    before = digest(installed / 'openDesign.exe')
    try:
        result = subprocess.run([str(installer), '/S'], timeout=60)
        assert result.returncode == 2, 'a second installer bypassed installation mutex'
        result = subprocess.run([str(installed / 'Uninstall.exe'), '/S', '_?=' + str(installed)], timeout=60)
        assert result.returncode == 2, 'uninstaller bypassed installation mutex'
        assert digest(installed / 'openDesign.exe') == before
    finally:
        kernel.CloseHandle(handle)
    print('PASS: installer and uninstaller refuse concurrent changes')


def locked_windows_upgrade(installer, installed, release_after_failure=False):
    import ctypes
    from ctypes import wintypes
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    kernel.CreateFileW.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    # A read handle denying FILE_SHARE_DELETE must prevent a directory rename.
    handle = kernel.CreateFileW(str(installed), 0x80000000, 3, None, 3, 0x02000000, None)
    if handle == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    before = {str(path.relative_to(installed)): digest(path) for path in installed.rglob('*') if path.is_file()}
    logs = Path(os.environ['LOCALAPPDATA']) / 'openDesign/Installer'
    previous_logs = set(logs.glob('*.log'))
    process = None
    try:
        # Prove the fixture denies a real rename before judging the installer.
        control = installed.with_name(installed.name + '-rename-control')
        try:
            installed.rename(control)
        except OSError as error:
            assert getattr(error, 'winerror', None) in (5, 32), repr(error)
        else:
            control.rename(installed)
            raise RuntimeError('Directory lock fixture did not prevent rename')
        process = subprocess.Popen([str(installer), '/S'])
        if release_after_failure:
            deadline = time.monotonic() + 60
            while time.monotonic() < deadline:
                current = set(logs.glob('*.log')) - previous_logs
                if any('backup: error=' in p.read_text(errors='replace') for p in current):
                    kernel.CloseHandle(handle)
                    handle = None
                    break
                if process.poll() is not None:
                    raise RuntimeError('Installer exited before reporting the held directory lock')
                time.sleep(.05)
            else:
                raise RuntimeError('Installer did not report the held directory lock')
        expected = 0 if release_after_failure else 1
        result = process.wait(timeout=180)
        assert result == expected, f'locked application directory: expected code {expected}, got {result}'
        current = set(logs.glob('*.log')) - previous_logs
        assert len(current) == 1, 'expected a persistent log for this installation'
        log = current.pop().read_text(errors='replace')
        assert 'backup: error=5 ' in log or 'backup: error=32 ' in log, log
        assert str(installed) in log, log
        if release_after_failure:
            assert 'activate: moved ' in log and 'registered: installed=' in log, log
    finally:
        if handle:
            kernel.CloseHandle(handle)
        if process is not None and process.poll() is None:
            process.kill()
            process.wait(timeout=30)
    after = {str(path.relative_to(installed)): digest(path) for path in installed.rglob('*') if path.is_file()}
    if not release_after_failure:
        assert before == after, 'failed installer changed the previous application'


def isolated_env(home):
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(('CANVAS_', 'OPENDESIGN_', 'OPENAI_', 'ANTHROPIC_', 'GEMINI_', 'GOOGLE_', 'AWS_'))}
    env.update(HOME=str(home), LIBGL_ALWAYS_SOFTWARE='1', OPENDESIGN_NO_ERROR_DIALOG='1',
               HTTP_PROXY='http://127.0.0.1:9', HTTPS_PROXY='http://127.0.0.1:9',
               ALL_PROXY='http://127.0.0.1:9', NO_PROXY='127.0.0.1,localhost,::1',
               http_proxy='http://127.0.0.1:9', https_proxy='http://127.0.0.1:9',
               all_proxy='http://127.0.0.1:9', no_proxy='127.0.0.1,localhost,::1')
    return env


def smoke(args):
    # Never install into or uninstall from a developer's real machine.
    if os.environ.get('GITHUB_ACTIONS') != 'true':
        raise RuntimeError('Native installer lifecycle is restricted to disposable GitHub runners')
    if shutil.which('node') is None:
        raise RuntimeError('Node.js is required to inspect the Electron shell')
    installer = args.installer.resolve()
    payload = args.payload.resolve()
    packager.validate_payload(payload, args.platform)
    with tempfile.TemporaryDirectory(prefix='opendesign-installer-') as directory, ExitStack() as cleanup:
        root = Path(directory)
        home = root / 'home'
        home.mkdir()
        env = isolated_env(home)
        data = root / 'data'
        profile = root / 'electron-profile'
        if args.platform == 'windows-amd64':
            env['APPDATA'] = str(home / 'AppData/Roaming')
            installed = Path(os.environ['LOCALAPPDATA']) / 'Programs/openDesign'
            relative_exe = Path('openDesign.exe')
            windows_custom_install_dir(installer, root)

            def install():
                subprocess.run([str(installer), '/S'], check=True, timeout=180)
                import winreg
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r'Software\Microsoft\Windows\CurrentVersion\Uninstall\openDesign') as key:
                    assert winreg.QueryValueEx(key, 'InstallLocation')[0] == str(installed)
                menu = Path(os.environ['APPDATA']) / 'Microsoft/Windows/Start Menu/Programs/openDesign'
                assert (menu / 'openDesign.lnk').is_file()
                assert (menu / 'Uninstall.lnk').is_file()
                desktop = Path(os.environ['USERPROFILE']) / 'Desktop/openDesign.lnk'
                assert desktop.is_file()

            def uninstall():
                subprocess.run([str(installed / 'Uninstall.exe'), '/S'], check=True, timeout=90)
                deadline = time.monotonic() + 90
                while installed.exists() and time.monotonic() < deadline:
                    time.sleep(.5)
                assert not installed.exists(), 'uninstall left shipped files or runtime directories'
        elif args.platform.startswith('darwin-'):
            installed = root / 'Applications/openDesign.app'
            relative_exe = Path('Contents/MacOS/openDesign')

            def install():
                mount = root / 'mounted'
                subprocess.run(['hdiutil', 'attach', '-readonly', '-nobrowse', '-mountpoint', str(mount), str(installer)], check=True)
                try:
                    assert (mount / 'Applications').is_symlink()
                    assert os.readlink(mount / 'Applications') == '/Applications'
                    if installed.exists():
                        shutil.rmtree(installed)
                    subprocess.run(['ditto', str(mount / 'openDesign.app'), str(installed)], check=True)
                    subprocess.run(['codesign', '--verify', '--deep', '--strict', str(installed)], check=True)
                finally:
                    subprocess.run(['hdiutil', 'detach', str(mount)], check=True)

            def uninstall():
                shutil.rmtree(installed)
        else:
            installed = Path('/opt/opendesign/openDesign-linux')
            relative_exe = Path('openDesign')

            def install():
                subprocess.run(['sudo', 'apt-get', 'install', '-y', '--reinstall', str(installer)], check=True, timeout=240)
                assert (installed / '.package-managed').read_text() == 'deb\n'
                assert Path('/usr/share/applications/opendesign.desktop').is_file()
                assert not (installed / 'cli').exists(), 'Electron payload contains the retired CLI runtime'

            def uninstall():
                subprocess.run(['sudo', 'dpkg', '--remove', 'opendesign'], check=True)
                assert not (installed / relative_exe).exists()

        portable = root / ('openDesign.app' if args.platform.startswith('darwin-') else 'portable')
        shutil.copytree(payload, portable, symlinks=True)
        process = launch(portable / relative_exe, env, data, profile, root / 'portable.log', cleanup)
        probe_cache(process, 'write')
        stop(process)
        with closing(sqlite3.connect(data / 'open_ai_canvas.db')) as db, db:
            db.execute("INSERT INTO projects (id,user_id,name,description,status,revision) VALUES ('installer-project','installer-user','Keep my project','Electron acceptance','draft',7)")
            db.execute("INSERT INTO system_settings (key,value_json) VALUES ('installer-setting','{\"preserve\":true}')")
        for name in ['assets/original.png', 'drafts/unsaved.json']:
            path = data / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b'preserve installer data')
        install()
        if args.platform == 'windows-amd64':
            concurrent_windows_install(installer, installed)
        shutil.rmtree(portable)
        for iteration in range(2):
            for source in payload.rglob('*'):
                if source.is_file() and not source.is_symlink():
                    assert digest(source) == digest(installed / source.relative_to(payload)), str(source)
            process = launch(installed / relative_exe, env, data, profile, root / f'installed-{iteration}.log', cleanup)
            if iteration == 0 and args.platform == 'windows-amd64':
                # Installing while openDesign is open must close it and upgrade cleanly.
                install()
                process.wait(timeout=30)
            else:
                probe_cache(process, 'read')
            stop(process)
            verify_data(data)
            if iteration == 0:
                if args.platform == 'windows-amd64':
                    locked_windows_upgrade(installer, installed)
                    locked_windows_upgrade(installer, installed, release_after_failure=True)
                else:
                    install()
        process = launch(installed / relative_exe, env, data, profile, root / 'installed-final.log', cleanup)
        probe_cache(process, 'read')
        stop(process)
        uninstall()
        verify_data(data)
        install()
        process = launch(installed / relative_exe, env, data, profile, root / 'reinstalled.log', cleanup)
        probe_cache(process, 'read')
        stop(process)
        verify_data(data)
        uninstall()
        verify_data(data)
        print('PASS: offline Electron startup, full payload, overwrite, rollback guard, uninstall and reinstall preserve project rows, settings, files and IndexedDB drafts; no paid generation')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--platform', choices=packager.SUFFIXES)
    parser.add_argument('--installer', type=Path)
    parser.add_argument('--payload', type=Path)
    args = parser.parse_args()
    if not all([args.platform, args.installer, args.payload]):
        parser.error('native lifecycle requires --platform, --installer and --payload')
    smoke(args)
