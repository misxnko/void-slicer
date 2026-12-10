# /// script
# requires-python = ">=3.12"
# dependencies = ["paho-mqtt==2.1.0"]
# [tool.orcaslicer.plugin]
# name = "3DPRINTICA PlateCycler"
# description = "Slice A1 or mini PlateCycler batches with installed templates; no converter EXE required."
# author = "3DPRINTICA"
# version = "0.13.1-review.1"
# ///
"""PlateCycler slicing and batch preparation for the modified OrcaSlicer build.

The native workflow uses installed model templates and Orca's printer connection.
The standalone converter and LAN helpers remain available for the legacy exporter.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
import xml.etree.ElementTree as ET
import zipfile
import zlib
from decimal import Decimal, InvalidOperation
import uuid
import ssl
import socket
import ftplib
import hmac
import ipaddress
import base64
import select

try:
    import orca
except ImportError:
    orca = None  # Allows independent verification of the conversion functions.

DEFAULT_VENDOR = ''
SESSION_KEY = f'{os.getpid()}-{os.urandom(6).hex()}'
_controller = None
MAX_A1_MODEL_HEIGHT_MM = 245.0
SUPPORTED_SWAP_HASHES = {'f720246075db58e8f9b4cdfe411f2c52d1c2eb28c4b4a57fe025ab60699b15ee', '4ef728153f68b6448fe33fcfbd30434623b1704c5254ae5e2718f6c3bdcc56f7'}
MINI_SWAP_HASHES = {'78281fdfb15abff0ba3082dd65a052f13a9f8b6de46afaaa0683744324a9926e', '7ef9ac7bec39b37ea9b11ff3a8021478fdcda9b8c2f46524de7e8f4b6e77db48'}
# Preview clearance policy: 5 mm below the mini template's initial Z175 move.
# This is a plugin restriction, not a vendor-rated or hardware-validated limit.
MODEL_HEIGHT_LIMITS = {'Bambu Lab A1': MAX_A1_MODEL_HEIGHT_MM, 'Bambu Lab A1 mini': 170.0}


def user_path(value):
    """Accept Windows 'Copy as path' text without interpreting shell commands."""
    value = str(value).strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ('"', "'"):
        value = value[1:-1]
    if not value:
        raise ValueError('Enter a file path under Setup.')
    return Path(os.path.expandvars(value)).expanduser()


def remove_file_if_present(path):
    path = Path(path)
    # Orca audits deletion before the OS checks existence. An unconditional
    # missing_ok unlink after a successful rename would ask to delete no file.
    if path.exists() or path.is_symlink():
        path.unlink()


def commit_output(stage, destination, cancel=None):
    """Commit a complete file without exposing a partial .gcode or replacing another file."""
    destination = Path(destination)
    sweep_stale_partials(destination.parent)
    temporary = destination.parent / f'.platecycler-{uuid.uuid4().hex}.partial'
    try:
        # A path-based exclusive open preserves Orca's storage-scoped audit
        # context. fdopen would request a separate, targetless descriptor grant.
        with temporary.open('xb') as out, Path(stage).open('rb') as src:
            while chunk := src.read(1024 * 1024):
                if cancel and cancel.is_set():
                    raise InterruptedError('Cancelled.')
                out.write(chunk)
            out.flush()
            os.fsync(out.fileno())
        if cancel and cancel.is_set():
            raise InterruptedError('Cancelled.')
        commit_staged(temporary, destination, cancel)
    finally:
        remove_file_if_present(temporary)


def commit_staged(temporary, destination, cancel=None):
    """Called on Orca's UI thread so a final-path permission request can be answered."""
    if cancel and cancel.is_set():
        raise InterruptedError('Cancelled.')
    if os.name == 'nt':
        # Windows rename is atomic on one volume and refuses an existing target.
        os.rename(temporary, destination)
    else:
        # Core-test equivalent on POSIX, where rename would overwrite an existing file.
        os.link(temporary, destination)
        Path(temporary).unlink()


def read_preferences(path):
    """A damaged preferences file must never prevent the setup form from opening."""
    try:
        data = json.loads(Path(path).read_text(encoding='utf-8-sig'))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    result = {}
    for key in ('vendor', 'slicer', 'output_folder'):
        if isinstance(data.get(key), str):
            result[key] = data[key]
    for key, low, high in (('loops', 1, 99), ('cooldown', 0, 60)):
        try:
            value = int(data[key])
            if low <= value <= high:
                result[key] = value
        except (KeyError, TypeError, ValueError, OverflowError):
            pass
    for key in ('final_eject','direct_print','use_ams'):
        if isinstance(data.get(key), bool):result[key] = data[key]
    if isinstance(data.get('ams_mapping'),dict):
        result['ams_mapping'] = {key:value for key,value in data['ams_mapping'].items()
            if key in ('1','2','3','4') and isinstance(value,int) and not isinstance(value,bool) and value in range(4)}
    return result


def protect_access_code(value, unprotect=False):
    """Windows DPAPI, current user. Never persist the LAN access code as plaintext."""
    if os.name != 'nt':raise RuntimeError('Secure LAN credential storage currently requires Windows.')
    import ctypes
    from ctypes import wintypes
    class Blob(ctypes.Structure):
        _fields_=[('length',wintypes.DWORD),('data',ctypes.POINTER(ctypes.c_ubyte))]
    crypt=ctypes.WinDLL('crypt32.dll',use_last_error=True,winmode=0x800)
    kernel=ctypes.WinDLL('kernel32.dll',use_last_error=True,winmode=0x800)
    pointer=ctypes.POINTER(Blob)
    crypt.CryptProtectData.argtypes=[pointer,wintypes.LPCWSTR,pointer,ctypes.c_void_p,ctypes.c_void_p,wintypes.DWORD,pointer]
    crypt.CryptProtectData.restype=wintypes.BOOL
    crypt.CryptUnprotectData.argtypes=[pointer,ctypes.c_void_p,pointer,ctypes.c_void_p,ctypes.c_void_p,wintypes.DWORD,pointer]
    crypt.CryptUnprotectData.restype=wintypes.BOOL
    kernel.LocalFree.argtypes=[ctypes.c_void_p];kernel.LocalFree.restype=ctypes.c_void_p
    if unprotect:
        raw=base64.b64decode(value,validate=True)
    else:
        if not re.fullmatch(r'[A-Za-z0-9]{8}',str(value)):raise ValueError('Enter the eight-character A1 LAN access code.')
        raw=value.encode('ascii')
    buffer=ctypes.create_string_buffer(raw)
    source=Blob(len(raw),ctypes.cast(buffer,ctypes.POINTER(ctypes.c_ubyte)));result=Blob()
    if unprotect:ok=crypt.CryptUnprotectData(ctypes.byref(source),None,None,None,None,1,ctypes.byref(result))
    else:ok=crypt.CryptProtectData(ctypes.byref(source),'3DPRINTICA A1 LAN',None,None,None,1,ctypes.byref(result))
    if not ok:raise RuntimeError(f'Windows could not protect or unlock the A1 access code for this user (error {ctypes.get_last_error()}).')
    try:payload=ctypes.string_at(result.data,result.length)
    finally:kernel.LocalFree(ctypes.cast(result.data,ctypes.c_void_p))
    return payload.decode('ascii') if unprotect else base64.b64encode(payload).decode('ascii')


def read_lan_settings(storage):
    try:
        settings=json.loads((Path(storage)/'printer-state.json').read_text(encoding='utf-8-sig'))
        if not isinstance(settings,dict):return None
        settings['host']=lan_host(settings['host'])
        if not re.fullmatch(r'[A-Za-z0-9_-]{4,64}',settings['serial']):return None
        settings['mqtt_sha256']=certificate_pin(settings['mqtt_sha256'])
        settings['ftp_sha256']=certificate_pin(settings['ftp_sha256'])
        if not isinstance(settings.get('access_code_dpapi'),str):return None
        settings.setdefault('printer_model','Bambu Lab A1') # Legacy A1-only settings.
        if settings['printer_model'] not in MODEL_HEIGHT_LIMITS:return None
        return settings
    except (OSError,ValueError,KeyError,TypeError):return None


def write_private_json(path, payload):
    path=Path(path);path.parent.mkdir(parents=True,exist_ok=True)
    temporary=path.with_suffix('.writing')
    try:
        with temporary.open('w',encoding='utf-8') as output:
            json.dump(payload,output);output.flush();os.fsync(output.fileno())
        os.replace(temporary,path)
    finally:remove_file_if_present(temporary)


STALE_AGE_SECONDS = 24 * 3600
SESSION_FOLDER_RE = re.compile(r'(\d+)-[0-9a-f]{12}')


def log_message(text):
    try:
        print('[PlateCycler] ' + text, file=sys.stderr)
    except Exception:
        pass


def pid_is_alive(pid):
    """Third-party-free liveness check. Unknown errors count as alive (never delete on doubt)."""
    pid = int(pid)
    if pid <= 0:
        return False
    if os.name == 'nt':
        import ctypes
        from ctypes import wintypes
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = kernel.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            # 5 = access denied: the process exists. 87 = invalid parameter: no such pid.
            return ctypes.get_last_error() != 87
        try:
            code = wintypes.DWORD()
            if not kernel.GetExitCodeProcess(handle, ctypes.byref(code)):
                return True
            return code.value == 259  # STILL_ACTIVE
        finally:
            kernel.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return True
    return True


def session_sweep_decision(name, pid_alive, age_seconds, current_key):
    """Pure policy: True means delete this session folder.

    A dead pid qualifies a folder at once. A live pid may be a slicer left open
    for days, so its folder is kept for a week; after that the pid is assumed to
    have been reused by an unrelated process.
    """
    if name == current_key:
        return False
    match = SESSION_FOLDER_RE.fullmatch(str(name))
    if not match:
        return False
    if age_seconds is None:
        return False
    if not pid_alive:
        return True
    return age_seconds > 7 * STALE_AGE_SECONDS


def newest_mtime(folder):
    newest = Path(folder).lstat().st_mtime
    for base, dirs, files in os.walk(folder, followlinks=False):
        for entry in dirs + files:
            try:
                newest = max(newest, os.lstat(os.path.join(base, entry)).st_mtime)
            except OSError:
                pass
    return newest


def sweep_stale_sessions(storage, now=None, current_key=None, alive=None):
    """Delete crashed/killed sessions' folders. Never raises; returns the removed names."""
    removed = []
    try:
        root = Path(storage) / 'sessions'
        current_key = SESSION_KEY if current_key is None else current_key
        alive = pid_is_alive if alive is None else alive
        now = time.time() if now is None else now
        if not root.is_dir() or root.is_symlink():
            return removed
        for folder in list(root.iterdir()):
            try:
                match = SESSION_FOLDER_RE.fullmatch(folder.name)
                if not match or not folder.is_dir() or folder.is_symlink():
                    continue
                if getattr(folder.lstat(), 'st_file_attributes', 0) & 0x400:
                    continue  # junction: never recurse through it
                age = now - newest_mtime(folder)
                if session_sweep_decision(folder.name, alive(int(match.group(1))), age, current_key):
                    shutil.rmtree(folder)
                    removed.append(folder.name)
            except Exception as error:
                log_message(f'Could not remove stale session {folder.name}: {error}')
    except Exception as error:
        log_message(f'Stale session sweep failed: {error}')
    return removed


def start_session_sweep(storage):
    """Run the sweep off the loading thread; a failure to start is not an error."""
    try:
        thread = threading.Thread(target=sweep_stale_sessions, args=(storage,), daemon=True, name='platecycler-sweep')
        thread.start()
        return thread
    except Exception as error:
        log_message(f'Could not start the stale session sweep: {error}')
        return None


def sweep_stale_partials(folder, now=None):
    """Remove other sessions' abandoned .platecycler-*.partial files older than 24 hours."""
    removed = []
    try:
        folder = Path(folder)
        now = time.time() if now is None else now
        own = f'.platecycler-{SESSION_KEY}.partial'
        for candidate in list(folder.glob('.platecycler-*.partial')):
            try:
                if candidate.name == own or candidate.is_symlink() or not candidate.is_file():
                    continue
                if now - candidate.stat().st_mtime > STALE_AGE_SECONDS:
                    candidate.unlink()
                    removed.append(candidate.name)
            except Exception as error:
                log_message(f'Could not remove stale partial {candidate.name}: {error}')
    except Exception as error:
        log_message(f'Stale partial sweep failed: {error}')
    return removed


def slicer_command(snapshot, slicer, root):
    root = Path(root)
    return [str(slicer), '--datadir', str(root / 'cli-profile'), '--slice', '0',
            '--debug', '1', '--outputdir', str(root), '--export-3mf', 'sliced.3mf', str(snapshot)]


def session_job_path(storage):
    return Path(storage) / 'sessions' / SESSION_KEY / 'job'


def local_registration_storage(source_file=None):
    """Predict only Orca's documented local-file layout before callbacks are available.

    The host storage API is unavailable during register_capabilities in 2.5 beta.
    Unknown/cloud layouts fall back to normal interactive process approval.
    """
    source = Path(source_file or __file__).resolve()
    if source.parent.parent.name == 'orca_plugins':
        return source.parent.parent / 'plugin_data' / source.stem
    return None


class SessionJob:
    """One exclusively created job folder per loaded plugin session, reused only after cleanup."""
    def __init__(self, storage):
        self.path = session_job_path(storage)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            self.path.mkdir()
        except FileExistsError:
            raise RuntimeError('This plugin session already has job files. Close its active job before starting another.') from None
        self.name = str(self.path)
        self.resolved_job = self.path.resolve()
        self.resolved_storage = Path(storage).resolve()
        self.closed = False

    def cleanup(self):
        if self.closed:
            return
        # Never recurse through a replacement junction or symlink.
        if self.path.exists():
            for candidate in (self.path, self.path.parent, self.path.parent.parent):
                attributes = candidate.lstat()
                if candidate.is_symlink() or getattr(attributes, 'st_file_attributes', 0) & 0x400:
                    raise OSError('The job folder or its session became a link; automatic cleanup was refused.')
            if self.path.resolve() != self.resolved_job or not self.path.resolve().is_relative_to(self.resolved_storage):
                raise OSError('The job folder resolved outside its session; automatic cleanup was refused.')
            shutil.rmtree(self.path)
            # Only remove empty containers, never another session's files.
            for container in (self.path.parent, self.path.parent.parent):
                try:
                    container.rmdir()
                except OSError:
                    pass
        self.closed = True


def default_output_folder(preferences=None):
    value = (preferences or {}).get('output_folder')
    if value:
        try:
            candidate = user_path(value)
            if candidate.is_absolute():
                return candidate
        except (ValueError, OSError):
            pass
    return Path.home() / 'Documents' / 'PlateCycler'


def output_stage_path(folder):
    return Path(folder) / f'.platecycler-{SESSION_KEY}.partial'


def reserve_output_stage(folder):
    path = output_stage_path(folder)
    sweep_stale_partials(folder)
    # A named exclusive open gets a path-specific write grant. Unlike mkstemp,
    # it does not trigger a separate FsCreate event for a new random path.
    with path.open('xb'):
        pass
    return path


def available_output_path(path):
    path = Path(path)
    if not path.exists():
        return path
    for index in range(2, 100000):
        candidate = path.with_name(f'{path.stem}_{index}{path.suffix}')
        if not candidate.exists():
            return candidate
    raise OSError('Too many output files with the same name. Choose another file name.')


def launch_slicer(snapshot, slicer, root):
    """Start on the UI thread with a command that remains stable for this Orca session."""
    root = Path(root)
    args = slicer_command(snapshot, slicer, root)
    environment = os.environ.copy()
    scratch = root / 'scratch'
    scratch.mkdir()
    environment['TEMP'] = environment['TMP'] = str(scratch)
    with (root / 'slicer.log').open('wb') as log:
        return subprocess.Popen(args, stdout=log, stderr=subprocess.STDOUT, env=environment,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)


def read_vendor_swap(exe, printer_model='Bambu Lab A1'):
    """Read a static web asset from a PyInstaller CArchive; never execute the EXE."""
    if printer_model not in MODEL_HEIGHT_LIMITS:
        raise ValueError('Select a Bambu Lab A1 or A1 mini printer profile.')
    mini = printer_model == 'Bambu Lab A1 mini'
    blob = user_path(exe).read_bytes()
    cookie = blob.rfind(b'MEI\014\013\012\013\016')
    if cookie < 0 or cookie + 88 > len(blob):
        raise ValueError("Unsupported PlateCycler EXE format. Select the original Chitu Windows EXE.")
    _, length, tocpos, toclen, _, _ = struct.unpack('!8sIIII64s', blob[cookie:cookie + 88])
    base = cookie + 88 - length
    if base < 0 or not (0 <= tocpos <= length) or tocpos + toclen > length:
        raise ValueError("Damaged PlateCycler EXE archive.")
    toc = blob[base + tocpos:base + tocpos + toclen]
    offset = 0
    candidates = []
    while offset < len(toc):
        if offset + 18 > len(toc):
            raise ValueError("Damaged PlateCycler archive index.")
        size, pos, csize, usize, compressed, _ = struct.unpack('!IIIIBc', toc[offset:offset + 18])
        if size < 18 or offset + size > len(toc):
            raise ValueError("Damaged PlateCycler archive entry.")
        name = toc[offset + 18:offset + size].rstrip(b'\0').decode('utf-8').replace('\\', '/')
        if re.fullmatch(r'browser/main-[\w-]+\.js', name):
            if usize > 10_000_000 or pos + csize > length:
                raise ValueError("Unexpected converter asset size.")
            data = blob[base + pos:base + pos + csize]
            source = (zlib.decompress(data) if compressed else data).decode('utf-8')
            # Static ECMAScript template literal; reject interpolation or unfamiliar escapes.
            for match in re.finditer(r'`((?:[^`\\]|\\.)*)`', source, re.S):
                raw = match.group(1)
                signatures = ('G0 Z175', 'G0 Y186.5', 'G0 X180') if mini else (';swap start 1', ';swap end')
                if not all(s in raw for s in signatures):
                    continue
                if '${' in raw:
                    raise ValueError("This converter uses a dynamic swap sequence; unsupported version.")
                raw = raw.replace('\r\n', '\n').replace('\r', '\n')
                escapes = {'\\': '\\', 'n': '\n', 'r': '\r', 't': '\t', '`': '`', '$': '$'}
                def unescape(m):
                    if m.group(1) not in escapes:
                        raise ValueError("Unsupported escape in the Chitu swap sequence.")
                    return escapes[m.group(1)]
                swap = re.sub(r'\\(.)', unescape, raw, flags=re.S)
                if not mini and not all(s in swap for s in ('G0 Z256', 'G0 X275.5', 'G0 Y263.5')):
                    raise ValueError("The converter's swap sequence does not match the supported A1 format.")
                candidates.append(swap.encode('utf-8'))
        offset += size
    if len(candidates) != 1:
        raise ValueError(f"Could not uniquely identify Chitu's {printer_model} swap sequence. No output was created.")
    if hashlib.sha256(candidates[0]).hexdigest() not in (MINI_SWAP_HASHES if mini else SUPPORTED_SWAP_HASHES):
        raise ValueError(f"This Chitu {printer_model} swap sequence has not been validated by this plugin version. Please report the converter version before generating a print job.")
    return candidates[0]


def project_printer_model(path):
    with zipfile.ZipFile(path) as archive:
        model = json.loads(archive.read('Metadata/project_settings.config')).get('printer_model')
    if model not in MODEL_HEIGHT_LIMITS:
        raise ValueError('Select a Bambu Lab A1 or Bambu Lab A1 mini printer profile.')
    return model


def load_swap_templates(storage, model=None, allow_partial=False):
    """Load model-specific, fingerprint-checked local data; never run code.

    model=None validates every model (strict). A model name validates only that
    model, so a damaged or missing template blocks only its own printer.
    allow_partial returns whichever models are valid and fails only if none are.
    """
    path = Path(storage) / 'swap-templates.json'
    if not path.is_file() or path.stat().st_size > 65536:
        raise ValueError('PlateCycler components are missing from this build. Install the complete PlateCycler build.')
    pack = json.loads(path.read_text(encoding='utf-8-sig'))
    if not isinstance(pack,dict) or pack.get('format') != 1 or not isinstance(pack.get('models'),dict):
        raise ValueError('The PlateCycler template pack is invalid.')
    known = [('Bambu Lab A1',SUPPORTED_SWAP_HASHES),('Bambu Lab A1 mini',MINI_SWAP_HASHES)]
    if model is not None:
        known = [item for item in known if item[0] == model]
        if not known:
            raise ValueError('Select a Bambu Lab A1 or A1 mini printer profile.')
    templates = {}
    first_error = None
    for name, hashes in known:
        try:
            entry = pack['models'].get(name)
            if not isinstance(entry,dict) or not isinstance(entry.get('gcode'),str):
                raise ValueError(f'The PlateCycler template pack is incomplete: the {name} template is missing from swap-templates.json.')
            data = entry['gcode'].encode('utf-8')
            digest = hashlib.sha256(data).hexdigest()
            if digest not in hashes or entry.get('sha256') != digest:
                raise ValueError(f'The {name} PlateCycler template in swap-templates.json failed its integrity check.')
            templates[name] = data
        except ValueError as error:
            if not allow_partial:
                raise
            first_error = first_error or error
    if allow_partial and not templates:
        raise first_error
    return templates


def prepared_swap(storage, model):
    if model not in MODEL_HEIGHT_LIMITS:
        raise ValueError('Select a Bambu Lab A1 or A1 mini printer profile.')
    return load_swap_templates(storage, model)[model]


def inspect_project(path, require_sliced=False, first_plate=1, last_plate=None):
    project_printer_model(path)
    with zipfile.ZipFile(path) as archive:
        settings = json.loads(archive.read('Metadata/project_settings.config'))
        root = ET.fromstring(archive.read('Metadata/model_settings.config'))
        plates = root.findall('plate')
        last_plate = len(plates) if last_plate is None else int(last_plate)
        first_plate = int(first_plate)
        if not 1 <= first_plate <= last_plate <= len(plates):
            raise ValueError('Choose a valid first and last plate from this project.')
        paths = []
        for plate in plates[first_plate - 1:last_plate]:
            meta = {m.get('key'): m.get('value') for m in plate.findall('metadata')}
            path = meta.get('gcode_file')
            if path and path in archive.namelist():
                paths.append(path)
            elif require_sliced:
                # Empty plates have no printable instances and are intentionally omitted.
                if plate.findall('model_instance'):
                    raise ValueError("A populated plate is missing sliced G-code. Please resolve its slicing error.")
        if require_sliced and not paths:
            raise ValueError("No sliced plates were produced. Check the project and slicer settings.")
        if len(paths) != len(set(paths)):
            raise ValueError("Duplicate sliced plate references in project.")
        return paths


def file_digests(path, cancel=None):
    sha, md5 = hashlib.sha256(), hashlib.md5()
    size = 0
    with Path(path).open('rb') as source:
        while chunk := source.read(1024 * 1024):
            if cancel and cancel.is_set():
                raise InterruptedError('Cancelled.')
            sha.update(chunk); md5.update(chunk); size += len(chunk)
    return {'sha256':sha.hexdigest(), 'md5':md5.hexdigest(), 'bytes':size}


def build_print_bundle(sliced, combined, destination, expected_sha256, loops=1, cooldown=10,
                       final_eject=True, cancel=None, first_plate=1, last_plate=None):
    """Make a single-plate 3MF containing only the verified, combined print program.

    This prepares a transport payload; it never connects to a printer. Source
    project settings and geometry are retained, like the tested Chitu converter.
    """
    combined, destination = Path(combined), Path(destination)
    loops, cooldown = int(loops), int(cooldown)
    if not 1 <= loops <= 99 or not 0 <= cooldown <= 60:
        raise ValueError('Invalid queue repetition or cooling settings.')
    digests = file_digests(combined, cancel)
    if digests['sha256'] != expected_sha256 or not digests['bytes']:
        raise ValueError('The combined G-code changed after preparation. It cannot be sent.')
    if digests['bytes'] >= 2_000_000_000:
        raise ValueError('This development transport supports combined G-code below 2 GB.')
    if destination.exists():
        raise FileExistsError('The prepared print package already exists.')
    paths = inspect_project(sliced, require_sliced=True, first_plate=first_plate, last_plate=last_plate)
    temporary = destination.with_name(destination.name + '.building')
    try:
        with zipfile.ZipFile(sliced) as archive:
            names = archive.namelist()
            if len(names) != len(set(names)):
                raise ValueError('The source archive contains duplicate entries.')
            for name in names:
                if '\\' in name or name.startswith('/') or ':' in name or '..' in name.split('/'):
                    raise ValueError('The source archive contains an unsafe entry path.')
            root = ET.fromstring(archive.read('Metadata/slice_info.config'))
            project_settings=json.loads(archive.read('Metadata/project_settings.config'))
            project_settings={key:value for key,value in project_settings.items()
                if not key.startswith('printhost_') and key not in ('print_host','bbl_access_code','bambu_access_code','access_code','password')}
            indexed = {}
            for plate in root.findall('plate'):
                values = {m.get('key'):m.get('value') for m in plate.findall('metadata')}
                index = values.get('index')
                if not index or index in indexed:
                    raise ValueError('Invalid plate indices in the sliced metadata.')
                indexed[index] = plate
            selected, filaments = [], {}
            prediction, weight = Decimal(0), Decimal(0)
            for path in paths:
                match = re.fullmatch(r'Metadata/plate_(\d+)\.gcode', path)
                if not match or match.group(1) not in indexed:
                    raise ValueError('A sliced plate has no matching print metadata.')
                plate = indexed[match.group(1)]
                selected.append(plate)
                values = {m.get('key'):m.get('value') for m in plate.findall('metadata')}
                try:
                    for key in ('prediction','weight'):
                        value = Decimal(values.get(key,'0'))
                        if not value.is_finite() or value < 0:
                            raise ValueError('Invalid sliced statistics.')
                        if key == 'prediction': prediction += value
                        else: weight += value
                    for filament in plate.findall('filament'):
                        attributes = dict(filament.attrib)
                        slot = attributes.get('id','')
                        if not slot.isdigit() or not 1 <= int(slot) <= len(project_settings.get('filament_type', [])):
                            raise ValueError('Invalid project filament slot.')
                        signature = (attributes.get('type',''),attributes.get('color','').upper(),
                                     attributes.get('tray_info_idx',''),attributes.get('nozzle_diameter',''))
                        if slot not in filaments:
                            filaments[slot] = {'attributes':attributes,'signature':signature,'used_m':Decimal(0),'used_g':Decimal(0)}
                        if filaments[slot]['signature'] != signature:
                            raise ValueError('A filament slot changes material or color across plates. Resolve its mapping before sending.')
                        for key in ('used_m','used_g'):
                            amount = Decimal(attributes.get(key,'0'))
                            if not amount.is_finite() or amount < 0:
                                raise ValueError('Invalid sliced filament usage.')
                            filaments[slot][key] += amount
                except InvalidOperation:
                    raise ValueError('Invalid numeric values in sliced metadata.') from None
            if not filaments or len(filaments) > 4:
                raise ValueError('A1 automatic batch printing requires one to four used filament slots.')
            merged = ET.fromstring(ET.tostring(selected[0]))
            for item in list(root):
                if item.tag == 'plate': root.remove(item)
            for item in list(merged):
                if item.tag in ('filament','object','warning','layer_filament_lists'):
                    merged.remove(item)
            def set_metadata(key, value):
                item = next((m for m in merged.findall('metadata') if m.get('key') == key),None)
                if item is None: item = ET.SubElement(merged,'metadata',{'key':key})
                item.set('value',str(value))
            swaps = len(paths)*loops - (0 if final_eject else 1)
            set_metadata('index',1)
            set_metadata('prediction',int(prediction*loops + swaps*cooldown*60))
            set_metadata('weight',str(weight*loops))
            for slot in sorted(filaments,key=int):
                entry = filaments[slot]
                attributes = dict(entry['attributes'])
                for key in ('used_m','used_g'): attributes[key] = str(entry[key]*loops)
                ET.SubElement(merged,'filament',attributes)
            seen_objects, seen_warnings = set(), set()
            for plate in selected:
                for item in plate:
                    if item.tag == 'object':
                        identity = item.get('identify_id')
                        if identity and identity not in seen_objects:
                            merged.append(ET.fromstring(ET.tostring(item)));seen_objects.add(identity)
                    elif item.tag == 'warning':
                        identity = tuple(sorted(item.attrib.items()))
                        if identity not in seen_warnings:
                            merged.append(ET.fromstring(ET.tostring(item)));seen_warnings.add(identity)
            root.append(merged)
            model = ET.fromstring(archive.read('Metadata/model_settings.config'))
            first = next(p for p in model.findall('plate')
                if any(m.get('key')=='gcode_file' and m.get('value')==paths[0] for m in p.findall('metadata')))
            first_meta = {m.get('key'):m.get('value') for m in first.findall('metadata')}
            new_model = ET.Element('config')
            new_plate = ET.SubElement(new_model,'plate')
            for key,value in (('plater_id','1'),('locked','false'),('gcode_file','Metadata/plate_1.gcode')):
                ET.SubElement(new_plate,'metadata',{'key':key,'value':value})
            image_targets = {'thumbnail_file':'Metadata/plate_1.png','thumbnail_no_light_file':'Metadata/plate_no_light_1.png',
                'top_file':'Metadata/top_1.png','pick_file':'Metadata/pick_1.png','pattern_bbox_file':'Metadata/plate_1.json'}
            copies = {}
            for key,target in image_targets.items():
                source = first_meta.get(key)
                if source and source in names:
                    copies[target] = source
                    ET.SubElement(new_plate,'metadata',{'key':key,'value':target})
            relationships = ET.Element('{http://schemas.openxmlformats.org/package/2006/relationships}Relationships')
            ET.SubElement(relationships,'{http://schemas.openxmlformats.org/package/2006/relationships}Relationship',
                {'Target':'/Metadata/plate_1.gcode','Id':'rel-1','Type':'http://schemas.bambulab.com/package/2021/gcode'})
            excluded = {'Metadata/model_settings.config','Metadata/slice_info.config','Metadata/custom_gcode_per_layer.xml',
                        'Metadata/project_settings.config',
                        'Metadata/_rels/model_settings.config.rels',
                        'Metadata/plate_1.gcode','Metadata/plate_1.gcode.md5',*copies.keys()}
            with temporary.open('xb') as output:
                with zipfile.ZipFile(output,'w',compression=zipfile.ZIP_DEFLATED,compresslevel=3,allowZip64=False) as packed:
                    for entry in archive.infolist():
                        if cancel and cancel.is_set(): raise InterruptedError('Cancelled.')
                        name = entry.filename
                        if name in excluded or re.fullmatch(r'Metadata/plate_\d+\.gcode(?:\.md5)?',name): continue
                        with archive.open(entry) as source, packed.open(name,'w') as target:
                            shutil.copyfileobj(source,target,1024*1024)
                    for target,source in copies.items(): packed.writestr(target,archive.read(source))
                    packed.writestr('Metadata/model_settings.config',ET.tostring(new_model,encoding='utf-8',xml_declaration=True))
                    packed.writestr('Metadata/project_settings.config',json.dumps(project_settings))
                    packed.writestr('Metadata/slice_info.config',ET.tostring(root,encoding='utf-8',xml_declaration=True))
                    packed.writestr('Metadata/_rels/model_settings.config.rels',ET.tostring(relationships,encoding='utf-8',xml_declaration=True))
                    with combined.open('rb') as source, packed.open('Metadata/plate_1.gcode','w') as target:
                        shutil.copyfileobj(source,target,1024*1024)
                    packed.writestr('Metadata/plate_1.gcode.md5',digests['md5'])
                output.flush();os.fsync(output.fileno())
        commit_staged(temporary,destination,cancel)
        result = file_digests(destination,cancel)
        result.update({'path':str(destination),'gcode_sha256':digests['sha256'],'gcode_md5':digests['md5'],
            'filaments':[dict(filaments[slot]['attributes']) for slot in sorted(filaments,key=int)],
            'print_count':len(paths)*loops})
        return result
    finally:
        remove_file_if_present(temporary)


class StartUncertain(RuntimeError):
    """The start command may have reached the printer. Never resend it automatically."""


class StartRejected(RuntimeError):
    """The printer explicitly rejected the attempted start."""


def lan_host(value, allow_loopback=False):
    address = ipaddress.ip_address(str(value).strip())
    if address.version != 4 or not address.is_private or address.is_multicast or address.is_unspecified:
        raise ValueError('Enter the A1’s private IPv4 LAN address.')
    if address.is_loopback and not allow_loopback:
        raise ValueError('A loopback address is only supported by the local test simulator.')
    return str(address)


def certificate_pin(value):
    value = str(value).replace(':','').replace(' ','').strip().lower()
    if not re.fullmatch(r'[a-f0-9]{64}',value):
        raise ValueError('A trusted SHA-256 printer certificate fingerprint is required.')
    return value


class PinnedPrinterTLS(ssl.SSLContext):
    """A self-signed printer certificate is accepted only when its exact pin matches."""
    def __new__(cls, pin, serial):
        return super().__new__(cls,ssl.PROTOCOL_TLS_CLIENT)

    def __init__(self, pin, serial):
        self.check_hostname = False
        self.verify_mode = ssl.CERT_NONE
        self.minimum_version = ssl.TLSVersion.TLSv1_2
        self.printer_pin = certificate_pin(pin)
        self.printer_serial = serial

    def wrap_socket(self, sock, *args, **kwargs):
        kwargs['server_hostname'] = self.printer_serial
        # paho normally defers the handshake. Pin validation must finish before
        # it can send MQTT credentials, so complete it within this wrapper.
        kwargs['do_handshake_on_connect'] = True
        wrapped = super().wrap_socket(sock,*args,**kwargs)
        actual = hashlib.sha256(wrapped.getpeercert(binary_form=True)).hexdigest()
        if not hmac.compare_digest(actual,self.printer_pin):
            wrapped.close()
            raise ssl.SSLError('The A1 certificate changed. Connection stopped before credentials were sent.')
        return wrapped


class ImplicitPrinterFTPS(ftplib.FTP_TLS):
    def connect(self, host='', port=990, timeout=15, source_address=None):
        self.host, self.port, self.timeout = host,port,timeout
        raw = socket.create_connection((host,port),timeout,source_address)
        try:
            self.sock = self.context.wrap_socket(raw,server_hostname=host)
        except BaseException:
            raw.close();raise
        self.af = self.sock.family
        self.file = self.sock.makefile('r',encoding=self.encoding)
        self.welcome = self.getresp()
        return self.welcome

    def ntransfercmd(self, cmd, rest=None):
        # FTP.ntransfercmd waits for the 150 response before this data TLS handshake.
        connection,size = ftplib.FTP.ntransfercmd(self,cmd,rest)
        if self._prot_p:
            raw = connection
            try:
                connection = self.context.wrap_socket(raw,server_hostname=self.host,session=self.sock.session)
            except BaseException:
                raw.close();raise
        return connection,size


def probe_printer_certificates(host, serial, *, mqtt_port=8883, ftp_port=990, timeout=10, allow_loopback=False):
    """Read public certificates only. This probe sends no access code or printer command."""
    host = lan_host(host,allow_loopback)
    if not re.fullmatch(r'[A-Za-z0-9_-]{4,64}',str(serial)):
        raise ValueError('Enter the printer’s case-sensitive serial number.')
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname=False;context.verify_mode=ssl.CERT_NONE
    context.minimum_version=ssl.TLSVersion.TLSv1_2
    pins = {}
    for key,port in (('mqtt_sha256',mqtt_port),('ftp_sha256',ftp_port)):
        with socket.create_connection((host,port),timeout) as raw:
            with context.wrap_socket(raw,server_hostname=serial) as connection:
                pins[key] = hashlib.sha256(connection.getpeercert(binary_form=True)).hexdigest()
    return pins


class BambuLANTransport:
    """Development LAN adapter: pinned TLS, verified upload, one start publication.

    The owner must enable a compatible LAN mode through the printer's own UI.
    This adapter does not use extracted signing keys or alter firmware/settings.
    """
    def __init__(self, host, serial, access_code, mqtt_pin, ftp_pin, *, mqtt_port=8883,
                 ftp_port=990, timeout=15, allow_loopback=False):
        self.host = lan_host(host,allow_loopback)
        if not re.fullmatch(r'[A-Za-z0-9_-]{4,64}',str(serial)):
            raise ValueError('Invalid printer serial number.')
        if not re.fullmatch(r'[A-Za-z0-9]{8}',str(access_code)):
            raise ValueError('Enter the eight-character LAN access code from the A1.')
        self.serial = serial
        self._access_code = access_code
        self.mqtt_pin, self.ftp_pin = certificate_pin(mqtt_pin),certificate_pin(ftp_pin)
        self.mqtt_port,self.ftp_port,self.timeout = int(mqtt_port),int(ftp_port),float(timeout)
        self._client = None
        self._connected = self._subscribed = False
        self._error = None
        self._status = {}
        self._state_time = self._file_time = 0.0
        self._active_sequence = self._active_remote = None
        self._reply = None
        self._start_invoked = self._start_confirmed = False
        self._owned_upload = None

    def _on_connect(self, client, userdata, flags, reason, properties):
        if reason.is_failure:
            self._error = RuntimeError('The A1 rejected the LAN login. Check the access code and supported LAN mode.')
            return
        self._connected = True
        result,_ = client.subscribe('device/'+self.serial+'/report',qos=0)
        if result: self._error = ConnectionError('Could not subscribe to the A1 status topic.')

    def _on_subscribe(self, client, userdata, mid, reasons, properties):
        if any(reason.is_failure for reason in reasons):
            self._error = ConnectionError('The A1 rejected the status subscription.')
        else:
            self._subscribed = True

    def _on_message(self, client, userdata, message):
        if message.topic != 'device/'+self.serial+'/report' or message.retain or len(message.payload)>1024*1024:
            return
        try: payload = json.loads(message.payload)
        except (ValueError,UnicodeError): return
        data = payload.get('print') if isinstance(payload,dict) else None
        if not isinstance(data,dict): return
        def merge(target, update):
            for key,value in update.items():
                if isinstance(value,dict) and isinstance(target.get(key),dict): merge(target[key],value)
                else: target[key] = value
        merge(self._status,data)
        now = time.monotonic()
        if 'gcode_state' in data:self._state_time = now
        if 'gcode_file' in data or 'subtask_name' in data:self._file_time = now
        if data.get('command') == 'project_file' and str(data.get('sequence_id')) == self._active_sequence:
            if str(data.get('result','')).upper() == 'SUCCESS': self._reply = True
            elif str(data.get('result','')).upper() in ('FAIL','FAILED','ERROR'):
                self._reply = False

    def _pump(self, cancel=None, timeout=0.05):
        if cancel and cancel.is_set():raise InterruptedError('Cancelled.')
        if self._error:raise self._error
        # Public external-loop API avoids paho's internal localhost wakeup
        # socketpair. All I/O remains on the one authorized printer connection.
        connection = self._client.socket()
        if connection is None:raise ConnectionError('The A1 LAN connection was interrupted.')
        pending = isinstance(connection,ssl.SSLSocket) and connection.pending()>0
        readable,writable,_ = select.select([connection],
            [connection] if self._client.want_write() else [],[],0 if pending else timeout)
        if pending or readable:
            if self._client.loop_read():raise ConnectionError('The A1 LAN connection was interrupted.')
        if writable:
            if self._client.loop_write():raise ConnectionError('The A1 LAN connection was interrupted.')
        if self._client.loop_misc():raise ConnectionError('The A1 LAN connection was interrupted.')
        if self._error:raise self._error

    def connect(self, cancel=None):
        if self._client is not None:raise RuntimeError('This LAN connection is already in use.')
        try: from paho.mqtt import client as mqtt
        except ImportError:
            raise RuntimeError('The LAN adapter requires paho-mqtt 2.1.0 in Orca’s plugin environment.') from None
        address,timeout = (self.host,self.mqtt_port),self.timeout
        class DirectLANClient(mqtt.Client):
            # paho 2.1 always binds ('',0) in its default socket factory, even
            # without a requested local interface. Leave interface selection to
            # the OS, so no unrelated bind permission or proxy is needed.
            def _create_socket_connection(client):
                return socket.create_connection(address,timeout=timeout)
        self._client = DirectLANClient(mqtt.CallbackAPIVersion.VERSION2,
            client_id='platecycler-'+uuid.uuid4().hex[:16],clean_session=True,
            protocol=mqtt.MQTTv311,reconnect_on_failure=False)
        self._client.connect_timeout = self.timeout
        self._client.username_pw_set('bblp',self._access_code)
        self._client.tls_set_context(PinnedPrinterTLS(self.mqtt_pin,self.serial))
        self._client.on_connect = self._on_connect
        self._client.on_subscribe = self._on_subscribe
        self._client.on_message = self._on_message
        self._client.connect(self.host,self.mqtt_port,keepalive=30)
        deadline = time.monotonic()+self.timeout
        while not (self._connected and self._subscribed):
            if time.monotonic()>deadline:raise TimeoutError('The A1 did not complete the LAN connection.')
            self._pump(cancel)

    def read_status(self, cancel=None):
        requested = time.monotonic()
        request = {'pushing':{'sequence_id':str(time.time_ns()&0x7fffffff),'command':'pushall'}}
        result = self._client.publish('device/'+self.serial+'/request',json.dumps(request),qos=0,retain=False)
        if result.rc:raise ConnectionError('Could not request fresh A1 status.')
        deadline = requested+self.timeout
        while self._state_time < requested:
            if time.monotonic()>deadline:raise TimeoutError('The A1 did not report a fresh printer state.')
            self._pump(cancel)
        return json.loads(json.dumps(self._status))

    def _open_ftp(self):
        connection = ImplicitPrinterFTPS(context=PinnedPrinterTLS(self.ftp_pin,self.serial),timeout=self.timeout)
        try:
            connection.connect(self.host,self.ftp_port,timeout=self.timeout)
            connection.login('bblp',self._access_code)
            connection.prot_p()
            return connection
        except BaseException:
            connection.close();raise

    def upload_verified(self, path, remote_name, cancel=None):
        if not re.fullmatch(r'platecycler_[a-f0-9]{32}\.gcode\.3mf',remote_name):
            raise ValueError('Invalid remote print filename.')
        connection = self._open_ftp()
        created = False
        try:
            existing = {name.replace('\\','/').rsplit('/',1)[-1] for name in connection.nlst()}
            if remote_name in existing:raise FileExistsError('This job already exists on the A1. It was not overwritten.')
            def pulse(_):self._pump(cancel,timeout=0)
            created = True
            self._owned_upload = remote_name
            with Path(path).open('rb') as source:
                connection.storbinary('STOR '+remote_name,source,blocksize=65536,callback=pulse)
            digest,size = hashlib.sha256(),0
            def receive(chunk):
                nonlocal size
                self._pump(cancel,timeout=0)
                digest.update(chunk);size+=len(chunk)
            connection.retrbinary('RETR '+remote_name,receive,blocksize=65536)
            return {'sha256':digest.hexdigest(),'bytes':size}
        except BaseException:
            connection.close()
            if created:
                # Cleanup may retry a file operation; print-start is never retried.
                try:
                    self.cleanup_upload(remote_name)
                except Exception:pass
            raise
        finally:
            connection.close()

    def cleanup_upload(self, remote_name):
        if remote_name != self._owned_upload or self._start_invoked:
            return
        connection = self._open_ftp()
        try:
            connection.delete(remote_name)
            self._owned_upload = None
        finally:
            connection.close()

    def start_once(self, request, cancel=None):
        if self._start_invoked:raise StartUncertain('A print start was already attempted on this connection.')
        if cancel and cancel.is_set():raise InterruptedError('Cancelled before print start.')
        body = request['print']
        self._active_sequence = str(body['sequence_id'])
        self._active_remote = body['url'].rsplit('/',1)[-1]
        self._reply = None
        self._start_invoked = True
        started = time.monotonic()
        publication = self._client.publish('device/'+self.serial+'/request',json.dumps(request),qos=0,retain=False)
        if publication.rc:raise StartUncertain('The A1 start command could not be confirmed.')
        while time.monotonic()<started+self.timeout:
            if self._reply is False:
                raise StartRejected('The A1 rejected print start. Check compatible LAN authorization and the printer’s displayed error.')
            if self._reply is True:
                self._start_confirmed=True
                return {'confirmed':True,'evidence':'matching_command_reply'}
            name = str(self._status.get('gcode_file','')).replace('\\','/').rsplit('/',1)[-1]
            task = self._status.get('subtask_name')
            if (self._state_time>=started and self._file_time>=started and
                str(self._status.get('gcode_state','')).upper() in ('PREPARE','RUNNING') and
                (name==self._active_remote or task==self._active_remote.removesuffix('.gcode.3mf'))):
                self._start_confirmed=True
                return {'confirmed':True,'evidence':'matching_live_job_status'}
            self._pump(cancel)
        raise StartUncertain('The A1 did not confirm this job. Do not resend until its state is checked.')

    def close(self):
        client,self._client = self._client,None
        if client is not None:
            try:
                if self._start_invoked and not self._start_confirmed and client.socket():
                    client.socket().shutdown(socket.SHUT_RDWR)
                    client.socket().close()
                client.disconnect()
            except Exception:pass
        self._access_code = None


class DeliveryLedger:
    def __init__(self, folder):
        self.folder = Path(folder)
        self.folder.mkdir(parents=True,exist_ok=True)

    def path(self, job_id):
        if not re.fullmatch(r'[a-f0-9]{32}',str(job_id)):
            raise ValueError('Invalid prepared job identity.')
        return self.folder / (job_id+'.json')

    def acquire_target(self, target):
        path = self.folder / ('target-'+hashlib.sha256(target.encode('utf-8')).hexdigest()+'.lock')
        # Keep one reusable file per target. Never unlink a lock file: another
        # process may already hold its inode. Kernel ownership ends on close/crash.
        handle = path.open('a+b',buffering=0)
        try:
            handle.seek(0)
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(handle.fileno(),msvcrt.LK_NBLCK,1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(),fcntl.LOCK_EX|fcntl.LOCK_NB)
        except OSError:
            handle.close()
            raise RuntimeError('Another delivery owns this A1. Wait for that operation to finish.') from None
        return handle

    def unresolved(self, target):
        records = []
        for path in sorted(self.folder.glob('*.json')):
            record = json.loads(path.read_text(encoding='utf-8-sig'))
            if record.get('target') == target and record.get('state') in ('STARTING','UNKNOWN'):
                self.path(record['job_id']) # Validate identity before any later update.
                records.append({key:record.get(key) for key in
                    ('job_id','bundle_sha256','remote_name','state')})
        return records

    def reserve(self, job_id, digest, target):
        path = self.path(job_id)
        if path.exists():
            raise FileExistsError('This delivery identity has already been used.')
        for existing in self.folder.glob('*.json'):
            previous = json.loads(existing.read_text(encoding='utf-8-sig'))
            if previous.get('target') == target and previous.get('state') in ('STARTING','UNKNOWN'):
                raise StartUncertain('An earlier start is unconfirmed. Check the A1 and resolve its delivery record before starting another batch.')
        record = {'job_id':job_id,'bundle_sha256':digest,'target':target,'state':'PREPARED','start_attempted':False}
        # An existing transaction is never silently reset, including after a crash.
        with path.open('x',encoding='utf-8') as output:
            json.dump(record,output);output.flush();os.fsync(output.fileno())
        return record

    def update(self, job_id, **fields):
        path = self.path(job_id)
        record = json.loads(path.read_text(encoding='utf-8-sig'))
        record.update(fields)
        temporary = path.with_suffix('.writing')
        try:
            with temporary.open('w',encoding='utf-8') as output:
                json.dump(record,output);output.flush();os.fsync(output.fileno())
            os.replace(temporary,path)
        finally:
            remove_file_if_present(temporary)
        return record


def require_ready_printer(status):
    if str(status.get('gcode_state','')).upper() not in ('IDLE','FINISH'):
        raise RuntimeError('The A1 is busy or has not reported a ready state. No print was started.')
    if status.get('sdcard') not in (True,1):
        raise RuntimeError('The A1 has not reported a ready SD card. No print was started.')


def print_request(bundle, remote_name, job_id, use_ams=False, mapping=None, status=None):
    if not re.fullmatch(r'platecycler_[a-f0-9]{32}\.gcode\.3mf',remote_name):
        raise ValueError('Invalid remote job filename.')
    filaments = bundle.get('filaments',[])
    if not filaments:
        raise ValueError('The prepared job has no filament mapping metadata.')
    maximum = max(int(f['id']) for f in filaments)
    if maximum > 4:
        raise ValueError('The A1 mapping uses unsupported project slots.')
    resolved = [-1]*maximum
    if not use_ams:
        if len(filaments) != 1:
            raise ValueError('A multi-material batch requires an explicit AMS Lite mapping.')
    else:
        trays = {}
        for module in (status or {}).get('ams',{}).get('ams',[]):
            if str(module.get('id')) != '0': continue
            for tray in module.get('tray',[]):
                if str(tray.get('id','')).isdigit(): trays[int(tray['id'])] = tray
        used = set()
        def color(value):
            value = str(value).lstrip('#').upper()
            return value[:6] if re.fullmatch(r'[0-9A-F]{6}(?:[0-9A-F]{2})?',value) else None
        for filament in filaments:
            slot = int(filament['id'])
            physical = (mapping or {}).get(str(slot))
            if isinstance(physical,bool) or not isinstance(physical,int) or physical not in range(4):
                raise ValueError('Map every project filament to an AMS Lite slot before printing.')
            if physical in used:
                raise ValueError('Each used project filament needs a distinct AMS Lite slot.')
            tray = trays.get(physical,{})
            if str(tray.get('tray_type','')).upper() != str(filament.get('type','')).upper():
                raise ValueError('A selected AMS Lite slot does not report the expected material.')
            expected, actual = color(filament.get('color')), color(tray.get('tray_color'))
            if not expected or actual != expected:
                raise ValueError('A selected AMS Lite slot does not report the expected color.')
            used.add(physical);resolved[slot-1] = physical
    return {'print':{'sequence_id':str(int(job_id[:8],16)&0x7fffffff),'command':'project_file',
        'param':'Metadata/plate_1.gcode','url':'file:///sdcard/'+remote_name,
        'subtask_name':remote_name.removesuffix('.gcode.3mf'),'md5':bundle['gcode_md5'],
        'project_id':'0','profile_id':'0','task_id':'0','subtask_id':'0','bed_type':'auto',
        'timelapse':False,'bed_leveling':True,'flow_cali':True,'vibration_cali':True,
        'layer_inspect':False,'use_ams':bool(use_ams),'ams_mapping':resolved}}


def deliver_prepared_job(bundle, transport, ledger, target, *, job_id=None, use_ams=False,
                         mapping=None, cancel=None, progress=None):
    """Upload a verified bundle, recheck readiness, and attempt its start at most once.

    `transport` implements connect/read_status/upload_verified/start_once/close.
    No real connection is constructed here; tests use a local simulated transport.
    """
    job_id = job_id or uuid.uuid4().hex
    reserved = attempted = False
    target_lock = None
    remote_name = None
    def check_cancel():
        if cancel and cancel.is_set(): raise InterruptedError('Cancelled before print start.')
    def stage(name):
        ledger.update(job_id,state=name)
        if progress: progress(name)
    try:
        actual = file_digests(bundle['path'],cancel)
        if actual['sha256'] != bundle['sha256'] or actual['bytes'] != bundle['bytes']:
            raise ValueError('The prepared print package changed. It cannot be uploaded.')
        target_lock = ledger.acquire_target(target)
        ledger.reserve(job_id,bundle['sha256'],target);reserved = True
        check_cancel()
        transport.connect(cancel)
        status = transport.read_status(cancel)
        require_ready_printer(status)
        # Validate material mapping before any file upload, and again before start.
        remote_name = 'platecycler_'+job_id+'.gcode.3mf'
        print_request(bundle,remote_name,job_id,use_ams,mapping,status)
        ledger.update(job_id,state='UPLOADING',remote_name=remote_name)
        if progress:progress('UPLOADING')
        receipt = transport.upload_verified(bundle['path'],remote_name,cancel)
        if receipt.get('sha256') != bundle['sha256'] or receipt.get('bytes') != bundle['bytes']:
            raise ValueError('The uploaded file failed its integrity check. No print was started.')
        stage('UPLOADED');check_cancel()
        status = transport.read_status(cancel)
        require_ready_printer(status)
        request = print_request(bundle,remote_name,job_id,use_ams,mapping,status)
        check_cancel()
        # Durable intent precedes the first byte of a print-start command.
        ledger.update(job_id,state='STARTING',start_attempted=True,remote_name=remote_name)
        attempted = True
        try:
            acknowledgement = transport.start_once(request,cancel)
            if acknowledgement.get('confirmed') is not True:
                raise StartUncertain('The printer did not confirm the start.')
        except StartRejected:
            ledger.update(job_id,state='REJECTED')
            raise
        except Exception:
            ledger.update(job_id,state='UNKNOWN')
            raise StartUncertain('Print start is unconfirmed. Check the A1 before taking further action; the command was not resent.') from None
        stage('STARTED')
        return {'job_id':job_id,'state':'STARTED','remote_name':remote_name,'start_confirmed':True}
    except Exception as error:
        if reserved and not attempted:
            retained = False
            if remote_name and hasattr(transport,'cleanup_upload'):
                try:transport.cleanup_upload(remote_name)
                except Exception:retained=True
            ledger.update(job_id,state='CANCELLED' if isinstance(error,InterruptedError) else 'FAILED',
                error_type=type(error).__name__,remote_file_retained=retained)
        raise
    finally:
        try: transport.close()
        except Exception: pass
        if target_lock is not None:
            target_lock.close()


def review_delivery_recovery(transport, ledger, target, *, expected=None,
                             operator_confirmed=False, cancel=None):
    """Read-only status review or explicit resolution; never uploads or starts.

    Resolution requires the exact previously reviewed records, a fresh ready
    status, and physical confirmation by the operator. It preserves every record.
    """
    target_lock = None
    try:
        if expected is not None and operator_confirmed is not True:
            raise ValueError('Confirm that you checked the physical printer before resolving this start.')
        target_lock = ledger.acquire_target(target)
        records = ledger.unresolved(target)
        if expected is not None and records != expected:
            raise ValueError('The unconfirmed delivery records changed. Check the printer status again.')
        if cancel and cancel.is_set():raise InterruptedError('Recovery cancelled.')
        transport.connect(cancel)
        status = transport.read_status(cancel)
        report = {'target':target,'records':records,'printer_state':str(status.get('gcode_state','UNKNOWN')),
                  'resolved':False}
        if expected is not None:
            require_ready_printer(status)
            if cancel and cancel.is_set():raise InterruptedError('Recovery cancelled.')
            for record in records:
                ledger.update(record['job_id'],state='RESOLVED',previous_state=record['state'],
                    resolution='operator_confirmed_ready',resolved_at=time.strftime('%Y-%m-%dT%H:%M:%SZ',time.gmtime()))
            report['resolved'] = True
        return report
    finally:
        try:transport.close()
        except Exception:pass
        if target_lock is not None:target_lock.close()


def merge_sliced(sliced, destination, swap, loops=1, cooldown=10, final_eject=True, cancel=None,
                 stage_path=None, defer_commit=False, first_plate=1, last_plate=None):
    """Stream full plate programs in metadata order, preserving Chitu's merge behavior."""
    loops, cooldown = int(loops), int(cooldown)
    if not 1 <= loops <= 99 or not 0 <= cooldown <= 60:
        raise ValueError("Loops must be 1–99; cooling time must be 0–60 minutes.")
    paths = inspect_project(sliced, require_sliced=True, first_plate=first_plate, last_plate=last_plate)
    printer_model = project_printer_model(sliced)
    mini = printer_model == 'Bambu Lab A1 mini'
    swap_hash = hashlib.sha256(swap).hexdigest()
    # Positive check: the program must be a pinned template of exactly this model.
    if swap_hash not in (MINI_SWAP_HASHES if mini else SUPPORTED_SWAP_HASHES):
        raise ValueError('The swap sequence does not match the project printer model. No output was created.')
    height_limit = MODEL_HEIGHT_LIMITS[printer_model]
    separator = (f'G4 P{cooldown * 60 * 1000}; {cooldown} min \n'.encode() if cooldown else b'') + swap
    if separator and not separator.endswith(b'\n'):
        separator += b'\n'  # The next plate must start on its own line.
    destination = Path(destination)
    if destination.exists():
        raise FileExistsError("That output file already exists. Choose a new name.")
    # Staged output stays in the temporary job folder. Final file appears only after validation.
    stage = Path(stage_path) if stage_path else Path(sliced).parent / 'combined.partial'
    count = 0
    queue_digest = hashlib.sha256()
    staged = False
    try:
        with zipfile.ZipFile(sliced) as archive, stage.open('wb') as out:
            last_byte = b''

            def write_piece(data):
                nonlocal last_byte
                out.write(data)
                queue_digest.update(data)
                if data:
                    last_byte = data[-1:]

            def write_separator():
                # Exactly one line break between a plate's last byte and the dwell/swap.
                if separator:
                    if last_byte not in (b'', b'\n'):
                        write_piece(b'\n')
                    write_piece(separator)
            for _ in range(loops):
                for path in paths:
                    if cancel and cancel.is_set():
                        raise InterruptedError("Cancelled.")
                    if count:
                        write_separator()
                    digest = hashlib.md5()
                    read_bytes = 0
                    with archive.open(path) as src:
                        while chunk := src.read(1024 * 1024):
                            if cancel and cancel.is_set():
                                raise InterruptedError('Cancelled.')
                            if b'\0' in chunk:
                                raise ValueError('A sliced plate contains binary data instead of text G-code.')
                            if read_bytes == 0:
                                height = re.search(rb'^;\s*max_z_height:\s*([0-9]+(?:\.[0-9]+)?)\s*$', chunk[:65536], re.M)
                                if mini and not height:
                                    raise ValueError('A1 mini sliced G-code is missing max_z_height. Re-slice with the supported Orca profile.')
                                if height and float(height.group(1)) > height_limit:
                                    raise ValueError(f'A plate exceeds the {printer_model} PlateCycler preview model height limit of {height_limit:g} mm. Reduce the model height before generating a swap job.')
                            digest.update(chunk)
                            write_piece(chunk)
                            read_bytes += len(chunk)
                    if read_bytes == 0:
                        raise ValueError('A sliced plate is empty. No output was created.')
                    checksum_file = path + '.md5'
                    if checksum_file in archive.namelist():
                        checksum = archive.read(checksum_file).decode('ascii').strip().lower()
                        if checksum != digest.hexdigest():
                            raise ValueError('A sliced plate failed its MD5 integrity check. No output was created.')
                    count += 1
            if final_eject:
                write_separator()
            out.flush()
            os.fsync(out.fileno())
        if stage.stat().st_size == 0:
            raise ValueError("The generated G-code is empty.")
        if cancel and cancel.is_set():
            raise InterruptedError("Cancelled.")
        size = stage.stat().st_size
        if defer_commit:
            staged = True
        else:
            commit_output(stage, destination, cancel)
        return {'plates': count, 'bytes': size,
                'gcode_sha256': queue_digest.hexdigest(),
                'swap_sha256': swap_hash, 'printer_model':printer_model, 'output': str(destination)}
    finally:
        if not staged:
            remove_file_if_present(stage)


def find_slicer():
    candidates = [Path(sys.executable), Path(sys.executable).parent.parent / 'orca-slicer.exe',
                  Path(sys.executable).parent / 'orca-slicer.exe', Path.cwd() / 'orca-slicer.exe']
    for candidate in candidates:
        if candidate.name.lower() == 'orca-slicer.exe' and candidate.is_file():
            return str(candidate.resolve())
    return ''


PAGE = r'''
<style>
body{padding:18px;font-family:system-ui;color:var(--orca-fg);font-size:13px}
h2{margin:0 0 5px;font-size:20px}p{line-height:1.5;color:var(--orca-muted)}
label{display:block;margin:15px 0 5px;font-weight:600}input{box-sizing:border-box;width:100%;padding:9px}
.row{display:flex;gap:12px}.row>div{flex:1}.check{display:flex;gap:8px;align-items:center;font-weight:400}
.check input{width:auto}button{margin-top:18px;padding:12px;width:100%;font-weight:650}
#cancel{margin-top:8px;background:transparent;color:var(--orca-fg)}
#status{white-space:pre-wrap;overflow-wrap:anywhere;padding:12px 0;line-height:1.6}
.small{font-size:11px}details{margin-top:15px}#job{font-weight:600}
</style>
<h2>PlateCycler <span style="color:#14b8a6">/ A1</span></h2>
<p>Current project → slice all plates → one G-code file.<br>Temporary files are removed automatically.</p>
<p id="job"></p>
<label class="check"><input id="direct_print" type="checkbox" disabled>Send and start the batch on my printer</label>
<div id="export_fields"><label for="output">Save final G-code as</label><input id="output" placeholder="C:\Prints\batch.platecycler.gcode"></div>
<div class="row"><div><label for="loops">Whole-queue loops</label><input id="loops" type="number" min="1" max="99" value="1"></div>
<div><label for="cooldown">Cooling minutes</label><input id="cooldown" type="number" min="0" max="60" value="10"></div></div>
<label class="check"><input id="final_eject" type="checkbox" checked>Eject after the last print (Chitu default)</label>
<p class="small">Plates run in project order. All filament slots keep their existing mappings. Cooling 0 disables the wait.</p>
<div id="lan_batch_options" hidden><label class="check"><input id="use_ams" type="checkbox">Use AMS Lite</label>
<div id="ams_options" hidden><p class="small">Map Orca’s project filament numbers to the physical AMS Lite slots. Material and color are checked before upload.</p>
<div class="row"><div><label for="map1">Project 1 → AMS</label><select id="map1"><option value="0">Slot 1</option><option value="1">Slot 2</option><option value="2">Slot 3</option><option value="3">Slot 4</option></select></div>
<div><label for="map2">Project 2 → AMS</label><select id="map2"><option value="0">Slot 1</option><option value="1" selected>Slot 2</option><option value="2">Slot 3</option><option value="3">Slot 4</option></select></div></div>
<div class="row"><div><label for="map3">Project 3 → AMS</label><select id="map3"><option value="0">Slot 1</option><option value="1">Slot 2</option><option value="2" selected>Slot 3</option><option value="3">Slot 4</option></select></div>
<div><label for="map4">Project 4 → AMS</label><select id="map4"><option value="0">Slot 1</option><option value="1">Slot 2</option><option value="2">Slot 3</option><option value="3" selected>Slot 4</option></select></div></div></div></div>
<details id="diagnostics"><summary>Advanced diagnostics</summary><label for="slicer">Detected OrcaSlicer executable</label><input id="slicer"></details>
<details id="lan_setup"><summary>Printer LAN connection</summary>
<label for="lan_model">Printer model / PlateCycler kit</label><select id="lan_model"><option value="Bambu Lab A1">A1 / C1</option><option value="Bambu Lab A1 mini">A1 mini / C1M</option></select>
<p class="small">Development LAN path. Physical A1 and A1 mini validation is pending. Use the address, serial and LAN access code from your own printer.</p>
<label for="lan_host">Printer LAN address</label><input id="lan_host" placeholder="192.168.1.100" autocomplete="off">
<label for="lan_serial">Printer serial number</label><input id="lan_serial" autocomplete="off">
<label for="lan_firmware">Firmware shown on printer</label><input id="lan_firmware" placeholder="01.08.01.00">
<button id="probe_lan" type="button" disabled>Read printer certificates</button>
<p id="fingerprints" class="small" style="overflow-wrap:anywhere;white-space:pre-wrap"></p>
<label class="check"><input id="trust_lan" type="checkbox">Trust these certificates for this printer on my local network</label>
<label for="lan_code">LAN access code</label><input id="lan_code" type="password" autocomplete="new-password" maxlength="8">
<button id="save_lan" type="button" disabled>Trust & save connection</button>
<p class="small">The access code is encrypted for your Windows user. Reading certificates does not log in, upload, or start a print.</p>
</details>
<details id="recovery"><summary>Review an unconfirmed print start</summary>
<p class="small">Check the A1 before clearing an unconfirmed start. This review never uploads a file or starts printing.</p>
<button id="check_recovery" type="button" disabled>Check A1 and delivery records</button>
<div id="recovery_report" style="white-space:pre-wrap;overflow-wrap:anywhere" role="status"></div>
<div id="recovery_confirm" hidden><label class="check"><input id="physical_checked" type="checkbox">I checked the physical A1. The earlier batch is finished or stopped, and the printer is ready for another batch.</label>
<button id="resolve_recovery" type="button" disabled>Resolve the reviewed start</button></div>
</details>
<button id="run" disabled>Slice & create PlateCycler G-code</button><button id="cancel" hidden>Cancel job</button>
<div id="status" role="status">Connecting to OrcaSlicer…</div>
<script>
const fields=['output','loops','cooldown','final_eject','slicer','direct_print','use_ams'];
let lanReady=false;
let recoveryAvailable=false, panelBusy=false;
let initialized=false;
let hostContextMissing=false;
function mode(){const direct=document.getElementById('direct_print').checked;document.getElementById('export_fields').hidden=direct;document.getElementById('lan_batch_options').hidden=!direct;document.getElementById('ams_options').hidden=!document.getElementById('use_ams').checked;document.getElementById('run').textContent=direct?'Slice & print on printer':'Slice & create PlateCycler G-code';}
function send(command){const m={command};for(const k of fields){const e=document.getElementById(k);m[k]=e.type==='checkbox'?e.checked:e.value;}m.ams_mapping={};for(let i=1;i<=4;i++)m.ams_mapping[String(i)]=Number(document.getElementById('map'+i).value);orca.postMessage(m);}
function connectOrca(){
if(!window.orca||typeof window.orca.onMessage!=='function'||typeof window.orca.postMessage!=='function'){setTimeout(connectOrca,100);return;}
orca.onMessage(m=>{if(m.command==='init'){initialized=true;for(const k of fields){if(m[k]!==undefined){const e=document.getElementById(k);if(e.type==='checkbox')e.checked=m[k];else e.value=m[k];}}document.getElementById('job').textContent=m.project;if(!m.slicer)document.getElementById('diagnostics').open=true;}
if(m.host_context_missing)hostContextMissing=true;
if(m.command==='init'){lanReady=!!m.lan_ready;if(!lanReady)document.getElementById('direct_print').checked=false;for(const key of ['host','serial','firmware','model'])if(m['lan_'+key])document.getElementById('lan_'+key).value=m['lan_'+key];if(m.ams_mapping)for(let i=1;i<=4;i++)if(m.ams_mapping[String(i)]!==undefined)document.getElementById('map'+i).value=m.ams_mapping[String(i)];}
if(m.lan_probe){document.getElementById('fingerprints').textContent='MQTT SHA-256: '+m.lan_probe.mqtt_sha256+'\nFTPS SHA-256: '+m.lan_probe.ftp_sha256;document.getElementById('trust_lan').checked=false;}
if(m.lan_saved){lanReady=true;document.getElementById('lan_code').value='';document.getElementById('direct_print').checked=true;}
if(m.recovery_reset){recoveryAvailable=false;document.getElementById('physical_checked').checked=false;document.getElementById('recovery_confirm').hidden=true;document.getElementById('recovery_report').textContent='Checking the A1 and its delivery records…';}
if(m.recovery_report){const r=m.recovery_report;recoveryAvailable=!r.resolved&&r.records.length>0;document.getElementById('physical_checked').checked=false;document.getElementById('recovery_confirm').hidden=!recoveryAvailable;document.getElementById('recovery_report').textContent='A1 '+r.target+': '+r.printer_state+'\n'+(r.resolved?'Reviewed records resolved. No print was started.':r.records.length?r.records.map(x=>x.state+' — '+x.job_id+'\n'+(x.remote_name||'No remote filename recorded')).join('\n'):'No unconfirmed starts for this A1.');document.getElementById('recovery').open=true;}
if(m.status!==undefined)document.getElementById('status').textContent=m.status;
if(m.next_output!==undefined)document.getElementById('output').value=m.next_output;
if(m.busy!==undefined){panelBusy=m.busy;document.getElementById('run').disabled=m.busy||!initialized;document.getElementById('cancel').hidden=!m.busy;for(const k of fields)document.getElementById(k).disabled=m.busy;document.getElementById('direct_print').disabled=m.busy||!lanReady;for(const id of ['lan_model','lan_host','lan_serial','lan_firmware','lan_code','trust_lan','probe_lan','save_lan','map1','map2','map3','map4','check_recovery','physical_checked'])document.getElementById(id).disabled=m.busy||!initialized;}document.getElementById('resolve_recovery').disabled=panelBusy||!recoveryAvailable||!document.getElementById('physical_checked').checked;mode();});
// Orca's bridge can drop early messages while its wx handler is registering.
// Keep requesting setup until the host acknowledges it, then switch to polling.
setInterval(()=>{if(!hostContextMissing)orca.postMessage({command:initialized?'poll':'init'});},650);
orca.postMessage({command:'init'});
}
document.getElementById('run').onclick=()=>send('run');document.getElementById('cancel').onclick=()=>send('cancel');
document.getElementById('direct_print').onchange=mode;document.getElementById('use_ams').onchange=mode;
document.getElementById('probe_lan').onclick=()=>orca.postMessage({command:'probe_lan',host:document.getElementById('lan_host').value,serial:document.getElementById('lan_serial').value});
document.getElementById('save_lan').onclick=()=>orca.postMessage({command:'save_lan',printer_model:document.getElementById('lan_model').value,host:document.getElementById('lan_host').value,serial:document.getElementById('lan_serial').value,firmware:document.getElementById('lan_firmware').value,access_code:document.getElementById('lan_code').value,trusted:document.getElementById('trust_lan').checked});
document.getElementById('check_recovery').onclick=()=>orca.postMessage({command:'check_recovery'});
document.getElementById('physical_checked').onchange=()=>{document.getElementById('resolve_recovery').disabled=panelBusy||!recoveryAvailable||!document.getElementById('physical_checked').checked;};
document.getElementById('resolve_recovery').onclick=()=>orca.postMessage({command:'resolve_recovery',operator_confirmed:document.getElementById('physical_checked').checked});
connectOrca();
</script>
'''


if orca:
    class PlateCycler(orca.script.ScriptPluginCapabilityBase):
        def __init__(self):
            global _controller
            super().__init__()
            self.panel = None
            self.worker = None
            self.cancel = threading.Event()
            self.status = 'Ready.'
            self.busy = False
            self.options = {}
            self.pending = None
            self.pending_lock = threading.Lock()
            self.trusted_probe = None
            self.probe_notification = None
            self.recovery_snapshot = None
            self.recovery_notification = None
            self.quick_requested = False
            _controller = self

        def get_name(self):
            return 'PlateCycler — Slice & create G-code'

        def execute(self):
            if os.name != 'nt':
                return orca.ExecutionResult.failure(orca.PluginResult.RecoverableError,
                    'This preview supports Windows and the Chitu Windows converter. Other platforms are not validated yet.')
            if not hasattr(orca.host.ui, 'create_dock_panel') or not hasattr(orca.host.plater(), 'export_3mf_copy'):
                return orca.ExecutionResult.failure(orca.PluginResult.RecoverableError,
                    'This plugin needs OrcaSlicer 2.5 with create_dock_panel and export_3mf_copy support.')
            # Native Script execution has a scoped owner. UI callbacks in some
            # 2.5 beta builds do not; never cache a path to bypass that failure.
            self.storage()
            self.finish_pending()
            if self.panel and self.panel.is_open():
                self.panel.show()
            else:
                self.panel = orca.host.ui.create_dock_panel(html=PAGE, title='3DPRINTICA PlateCycler',
                    width=400, height=740, on_message=self.on_message, on_close=self.on_close, dock='right')
            return orca.ExecutionResult.success('PlateCycler panel opened.')

        def storage(self):
            return Path(orca.host.plugin.storage())

        def on_close(self):
            self.quick_requested = False
            self.cancel.set()
            try:
                self.storage()
                self.finish_pending()
            except RuntimeError:
                self.status = 'Orca did not supply a plugin callback context. Pending files will be handled by the next scoped action or unload.'
            self.panel = None

        def on_cancelled(self):
            self.quick_requested = False
            self.cancel.set()

        def on_unload(self):
            global _controller
            self.quick_requested = False
            self.cancel.set()
            ui = getattr(getattr(orca,'host',None),'ui',None)
            if hasattr(ui,'native_platecycler_close'):
                try:orca.host.ui.native_platecycler_close()
                except RuntimeError:pass
            # Orca drains its own Script tasks, but this plugin owns a separate
            # thread for slicing/network work. Keep the module and controller
            # alive until that thread has stopped and completed its cleanup.
            worker = self.worker
            if worker is not None and worker is not threading.current_thread():
                worker.join()
            self.panel = None
            self.finish_pending()
            if _controller is self:
                _controller = None

        def post(self, payload):
            if self.panel and self.panel.is_open():
                self.panel.post(payload)

        def current_options(self):
            project = orca.host.plater().project_path()
            defaults = {'slicer': find_slicer(), 'loops': 1,
                        'cooldown': 10, 'final_eject': True, 'direct_print': False,
                        'use_ams': False, 'ams_mapping': {str(i):i-1 for i in range(1,5)}}
            preferences = read_preferences(self.storage() / 'preferences.json')
            defaults.update(preferences)
            defaults.pop('vendor',None)
            try:
                load_swap_templates(self.storage(), allow_partial=True)
                defaults['templates_ready'] = True
            except (OSError,ValueError,TypeError):
                defaults['templates_ready'] = False
            folder = default_output_folder(preferences)
            lan = read_lan_settings(self.storage())
            defaults.update(lan_ready=bool(lan))
            if not lan:defaults['direct_print'] = False
            if lan:
                defaults.update(lan_host=lan['host'],lan_serial=lan['serial'],lan_firmware=lan.get('firmware_reported',''),lan_model=lan.get('printer_model','Bambu Lab A1'))
            stem = Path(project).stem if project else 'A1_batch'
            defaults['output'] = str(available_output_path(folder / (stem + '.platecycler.gcode')))
            defaults['project'] = Path(project).name if project else 'Unsaved current project'
            return defaults

        def quick_slice(self):
            # Script actions run on Orca's worker, whereas project capture and
            # project_path require its UI thread. Let the panel's next native
            # init/poll callback start the job without touching plater here.
            if self.busy:
                return orca.ExecutionResult.skipped('A PlateCycler job is already running. Its panel is open.')
            self.quick_requested = True
            result = self.execute()
            if result.status != orca.PluginResult.Success:
                self.quick_requested = False
                return result
            return orca.ExecutionResult.success('PlateCycler queued. Its panel will start the job on the UI thread.')

        def run_quick_request(self):
            if not self.quick_requested:
                return
            self.quick_requested = False
            if self.busy:
                return
            try:
                options = self.current_options()
                self.options = options
                self.post(dict(options, command='init', status=self.status, busy=self.busy))
                if not options.get('templates_ready') or not options.get('slicer'):
                    self.status = 'PlateCycler components are missing from this build.'
                    self.post({'status':self.status,'busy':False})
                    return orca.ExecutionResult.skipped(self.status)
                self.start(options)
                return orca.ExecutionResult.success('Slicing the current project for PlateCycler. Follow progress in the panel.')
            except Exception as error:
                self.status = str(error)
                self.post({'status':self.status, 'busy':self.busy})
                return orca.ExecutionResult.failure(orca.PluginResult.RecoverableError, self.status)

        def on_message(self, message):
            try:
                # This also validates audit attribution before filesystem,
                # network, credential, process, or worker operations begin.
                # A cached storage path would conceal the host's missing scope.
                try:
                    self.storage()
                except RuntimeError:
                    self.post({'status':'This Orca build needs a plugin-host update before PlateCycler controls can run safely. No job was started.',
                               'busy':self.busy,'host_context_missing':True})
                    return
                command = message.get('command')
                if command == 'poll':
                    self.finish_pending()
                    if self.probe_notification:
                        notification, self.probe_notification = self.probe_notification, None
                        self.post(notification)
                    if self.recovery_notification:
                        notification, self.recovery_notification = self.recovery_notification, None
                        self.post(notification)
                    self.post({'status': self.status, 'busy': self.busy})
                elif command == 'init':
                    defaults = self.current_options()
                    self.options = defaults
                    self.post(dict(defaults, command='init',
                                   status=self.status, busy=self.busy))
                if command in ('init','poll') and self.quick_requested:
                    self.run_quick_request()
                if command == 'cancel':
                    self.quick_requested = False
                    self.cancel.set()
                    self.status = 'Cancelling and removing temporary files…'
                elif command == 'run':
                    self.quick_requested = False
                    self.start(message)
                elif command == 'probe_lan':
                    self.probe_connection(message)
                elif command == 'save_lan':
                    self.save_connection(message)
                elif command in ('check_recovery','resolve_recovery'):
                    self.recover_connection(message,resolve=command=='resolve_recovery')
            except Exception as error:
                self.status = str(error)
                self.post({'status': self.status, 'busy': self.busy})

        def probe_connection(self, message):
            if self.busy:
                return
            host = lan_host(message.get('host',''))
            serial = str(message.get('serial','')).strip()
            if not re.fullmatch(r'[A-Za-z0-9_-]{4,64}',serial):
                raise ValueError('Enter the Printer serial number from its settings.')
            # Request the network grant in a UI callback before worker socket use.
            socket.getaddrinfo(host,8883)
            self.trusted_probe = None
            self.cancel.clear()
            self.busy = True
            self.status = 'Reading A1 TLS certificates. No credentials or print commands are sent.'
            def probe():
                try:
                    pins = probe_printer_certificates(host,serial)
                    if self.cancel.is_set():
                        raise InterruptedError('Certificate check cancelled.')
                    self.trusted_probe = dict(pins,host=host,serial=serial)
                    self.probe_notification = {'lan_probe':pins}
                    self.status = 'Review the certificate fingerprints and trust this A1 to save its connection.'
                except Exception as error:
                    self.status = str(error)
                finally:
                    self.busy = False
            self.worker = threading.Thread(target=probe,daemon=True)
            self.worker.start()
            self.post({'busy':True,'status':self.status})

        def save_connection(self, message):
            if self.busy:
                return
            probe = self.trusted_probe
            if message.get('trusted') is not True or not probe:
                raise ValueError('Read and trust the A1 certificates before saving.')
            if message.get('host','').strip() != probe['host'] or message.get('serial','').strip() != probe['serial']:
                raise ValueError('The printer address changed. Read its certificates again.')
            firmware = str(message.get('firmware','')).strip()
            if firmware and not re.fullmatch(r'\d{2}\.\d{2}\.\d{2}\.\d{2}',firmware):
                raise ValueError('Enter firmware in the form 01.08.01.00.')
            encrypted = protect_access_code(str(message.get('access_code','')).strip())
            printer_model = message.get('printer_model','Bambu Lab A1')
            if printer_model not in MODEL_HEIGHT_LIMITS:
                raise ValueError('Choose A1 or A1 mini for this LAN connection.')
            write_private_json(self.storage() / 'printer-state.json',dict(probe,
                firmware_reported=firmware,access_code_dpapi=encrypted,printer_model=printer_model))
            self.recovery_snapshot = None
            self.status = 'A1 connection saved with Windows encryption. Physical compatibility still needs a supervised test.'
            self.post({'lan_saved':True,'lan_ready':True,'busy':False,'status':self.status})

        def runtime_connection(self):
            lan = read_lan_settings(self.storage())
            if not lan:raise ValueError('Complete A1 LAN setup first.')
            lan = dict(lan,access_code=protect_access_code(lan['access_code_dpapi'],unprotect=True))
            socket.getaddrinfo(lan['host'],8883)
            return lan

        def recover_connection(self, message, resolve=False):
            if self.busy:return
            lan = self.runtime_connection()
            expected = None
            if resolve:
                if message.get('operator_confirmed') is not True:
                    raise ValueError('Confirm that you checked the physical printer first.')
                snapshot = self.recovery_snapshot
                if not snapshot or snapshot['target'] != lan['serial']:
                    raise ValueError('Check this A1 and its delivery records before resolving a start.')
                expected = snapshot['records']
                if not expected:raise ValueError('No unconfirmed starts were reviewed.')
            else:
                self.recovery_snapshot = None
            folder = self.storage() / 'deliveries'
            self.cancel.clear();self.busy=True
            self.status = 'Reading A1 status and reviewing delivery records. No print command will be sent.'
            def recover():
                try:
                    transport = BambuLANTransport(lan['host'],lan['serial'],lan['access_code'],
                                                   lan['mqtt_sha256'],lan['ftp_sha256'])
                    report = review_delivery_recovery(transport,DeliveryLedger(folder),lan['serial'],
                        expected=expected,operator_confirmed=resolve,cancel=self.cancel)
                    self.recovery_snapshot = None if report['resolved'] else report
                    self.recovery_notification = {'recovery_report':report}
                    self.status = 'Reviewed start resolved. No print was started.' if report['resolved'] else 'A1 status reviewed. Check the physical printer before resolving an unconfirmed start.'
                except Exception as error:
                    self.recovery_snapshot = None
                    self.status = str(error)
                finally:self.busy=False
            self.worker = threading.Thread(target=recover,daemon=True)
            self.worker.start()
            self.post({'busy':True,'status':self.status,'recovery_reset':True})

        def start(self, options):
            if self.busy:
                return
            direct = options.get('direct_print') is True
            lan = self.runtime_connection() if direct else None
            destination = user_path(options['output']) if not direct else None
            if not direct and (not destination.is_absolute() or destination.suffix.lower() != '.gcode'):
                raise ValueError('Enter a full output path ending in .gcode.')
            if not direct and destination.exists():
                raise FileExistsError('That output file already exists. Change its name before generating another job.')
            create_default_folder = not direct and not destination.parent.exists() and destination.parent == default_output_folder()
            if not direct and not create_default_folder and not destination.parent.is_dir():
                raise ValueError('The output folder does not exist. Choose an existing folder.')
            loops, cooling = int(options['loops']), int(options['cooldown'])
            if not 1 <= loops <= 99 or not 0 <= cooling <= 60:
                raise ValueError('Loops must be 1–99; cooling must be 0–60 minutes.')
            slicer = user_path(options['slicer'])
            if not slicer.is_file() or slicer.name.lower() != 'orca-slicer.exe':
                raise ValueError('Select the OrcaSlicer orca-slicer.exe executable under Setup.')
            # Reserve this exact staging path on the UI thread. Orca's audit grants
            # are per-path; a disposable probe cannot authorize a different filename.
            partial = None
            job = None
            process = None
            try:
                if create_default_folder:
                    destination.parent.mkdir(parents=True, exist_ok=True)
                self.storage().mkdir(parents=True, exist_ok=True)
                self.storage_path = self.storage()
                job = SessionJob(self.storage())
                if direct:
                    destination = Path(job.name) / 'combined.gcode'
                partial = reserve_output_stage(destination.parent)
                snapshot = Path(job.name) / 'current-project.3mf'
                orca.host.plater().export_3mf_copy(str(snapshot))
                inspect_project(snapshot)
                printer_model = project_printer_model(snapshot)
                if lan and lan.get('printer_model','Bambu Lab A1') != printer_model:
                    raise ValueError('The project printer model does not match the saved LAN connection. Select and save the correct printer model in LAN setup.')
                swap = prepared_swap(self.storage(), printer_model)
                prefs = {k: options[k] for k in ('slicer', 'loops', 'cooldown', 'final_eject')}
                prefs['slicer'] = str(slicer)
                if not direct:
                    prefs['output_folder'] = str(destination.parent)
                else:
                    prefs['output_folder'] = str(default_output_folder(read_preferences(self.storage() / 'preferences.json')))
                prefs.update(direct_print=direct,use_ams=options.get('use_ams') is True,
                             ams_mapping=options.get('ams_mapping',{}))
                write_private_json(self.storage() / 'preferences.json', prefs)
                self.cancel.clear()
                self.status = 'Slicing all plates in the current project…'
                self.busy = True
                process = launch_slicer(snapshot, slicer, Path(job.name))
                self.worker = threading.Thread(target=self.generate,
                    args=(job, process, destination, swap, loops, cooling, bool(options['final_eject']), partial,
                          lan, options.get('use_ams') is True, options.get('ams_mapping',{})), daemon=True)
                self.worker.start()
            except BaseException:
                self.busy = False
                if process and process.poll() is None:
                    process.terminate()
                    process.wait(timeout=10)
                if partial:
                    remove_file_if_present(partial)
                if job:
                    job.cleanup()
                raise
            self.post({'status': self.status, 'busy': True})

        def finish_pending(self):
            # All callers are native UI/lifecycle callbacks. No UI call runs in the worker.
            with self.pending_lock:
                pending, self.pending = self.pending, None
            if pending is None:
                return
            job, partial, destination, info = pending
            try:
                if info.get('delivery'):
                    self.status = f"Printer accepted the batch start: {info['plates']} print(s). Monitor the printer for the first hardware test. Local temporary files removed."
                else:
                    # The staged file is already complete and validated. A cancel
                    # (for example closing the panel) must not discard it.
                    commit_staged(partial, destination)
                    self.status = f"Ready: {info['plates']} print(s), {info['bytes'] / 1048576:.1f} MB.\n{destination}\nPrint the final G-code using your normal PlateCycler method."
                    self.post({'next_output': str(available_output_path(destination))})
            except Exception as error:
                self.status = str(error)
            finally:
                try:
                    try:
                        remove_file_if_present(partial)
                    finally:
                        job.cleanup()
                except OSError as error:
                    self.status += '\nTemporary-file cleanup failed: ' + str(error)
                self.busy = False

        def generate(self, job, process, destination, swap, loops, cooling, final_eject, partial,
                     lan=None, use_ams=False, mapping=None):
            deferred = False
            try:
                root = Path(job.name)
                result = root / 'sliced.3mf'
                deadline = time.monotonic() + 7200
                while process.poll() is None:
                    if self.cancel.wait(0.2):
                        raise InterruptedError('Cancelled. Temporary files removed.')
                    if time.monotonic() > deadline:
                        raise TimeoutError('Slicing exceeded two hours. Reduce the job size and try again.')
                if process.returncode or not result.is_file():
                    tail = (root / 'slicer.log').read_text(encoding='utf-8', errors='replace')[-2500:]
                    raise RuntimeError('OrcaSlicer could not slice this project.\n' + tail)
                if self.cancel.is_set():
                    raise InterruptedError('Cancelled.')
                self.status = 'Combining plates using the matching Chitu swap sequence…'
                info = merge_sliced(result, destination, swap, loops, cooling, final_eject, self.cancel,
                                    stage_path=partial, defer_commit=True)
                if lan:
                    self.status = 'Preparing the verified A1 print package…'
                    bundle = build_print_bundle(result,partial,root / 'batch.gcode.3mf',info['gcode_sha256'],
                                                loops=loops,cooldown=cooling,final_eject=final_eject,cancel=self.cancel)
                    transport = BambuLANTransport(lan['host'],lan['serial'],lan['access_code'],
                                                  lan['mqtt_sha256'],lan['ftp_sha256'])
                    info['delivery'] = deliver_prepared_job(bundle,transport,DeliveryLedger(self.storage_path / 'deliveries'),
                        lan['serial'],use_ams=use_ams,mapping=mapping,cancel=self.cancel,
                        progress=lambda state:setattr(self,'status',{'UPLOADING':'Uploading and verifying the batch on A1…',
                            'UPLOADED':'Upload verified. Checking printer readiness…','STARTED':'Printer accepted the batch start.'}.get(state,state)))
                with self.pending_lock:
                    if self.cancel.is_set() and not info.get('delivery'):
                        raise InterruptedError('Cancelled.')
                    self.pending = (job, partial, destination, info)
                    deferred = True
                    self.status = 'Printer accepted the batch start.' if info.get('delivery') else 'Saving the completed G-code. Approve the output-path permission in Orca if requested…'
            except Exception as error:
                self.status = str(error)
            finally:
                if process and process.poll() is None:
                    process.terminate()
                    try:
                        process.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait()
                if not deferred:
                    try:
                        try:
                            remove_file_if_present(partial)
                        finally:
                            job.cleanup()
                    except OSError as error:
                        self.status += '\nCould not remove all temporary files: ' + str(error)
                    self.busy = False


    class SliceForPlateCycler(orca.script.ScriptPluginCapabilityBase):
        current_plate_only = False

        def get_name(self):
            return 'Slice for PlateCycler'

        def is_slice_menu_action(self):
            # Exposed in the top-right Slice dropdown by this build.
            return True

        def execute(self):
            controller = _controller or PlateCycler()
            ui = getattr(getattr(orca,'host',None),'ui',None)
            if hasattr(ui,'native_platecycler_slice'):
                try:
                    storage = controller.storage()
                    load_swap_templates(storage, allow_partial=True)
                    orca.host.ui.native_platecycler_close()
                    job = SessionJob(storage)
                    try:
                        if self.current_plate_only:
                            orca.host.ui.native_platecycler_slice(job.name,'Print with PlateCycler','Build PlateCycler batch',current_plate_only=True)
                        else:
                            orca.host.ui.native_platecycler_slice(job.name,'Print with PlateCycler','Build PlateCycler batch')
                    except BaseException:
                        job.cleanup()
                        raise
                    return orca.ExecutionResult.success('')
                except Exception as error:
                    return orca.ExecutionResult.failure(orca.PluginResult.RecoverableError,str(error))
            if self.current_plate_only:
                return orca.ExecutionResult.failure(orca.PluginResult.RecoverableError,
                    'Use the updated PlateCycler Orca build to slice only the current plate.')
            return controller.quick_slice()


    class SliceCurrentPlateForPlateCycler(SliceForPlateCycler):
        current_plate_only = True

        def get_name(self):
            return 'Slice current plate for PlateCycler'


    class PrintWithPlateCycler(orca.script.ScriptPluginCapabilityBase):
        def get_name(self):return 'Print with PlateCycler'
        def execute(self):
            try:
                orca.host.ui.native_platecycler_print()
                return orca.ExecutionResult.success('')
            except Exception as error:
                return orca.ExecutionResult.failure(orca.PluginResult.RecoverableError,str(error))


    class BuildPlateCyclerBatch(orca.script.ScriptPluginCapabilityBase):
        def __init__(self):
            super().__init__()
            self.cancel = threading.Event()
        def get_name(self):return 'Build PlateCycler batch'
        def on_cancelled(self):self.cancel.set()
        def execute(self):
            try:
                request = orca.host.ui.native_platecycler_request()
                source = Path(request['source'])
                model = project_printer_model(source)
                if model != request['printer_model']:
                    raise ValueError('The prepared slices do not match this printer model.')
                swap = prepared_swap(Path(orca.host.plugin.storage()),model)
                settings = dict(loops=int(request['loops']),cooldown=int(request['cooldown']),
                                final_eject=request['final_eject'] is True,cancel=self.cancel,
                                first_plate=int(request.get('first_plate',1)),last_plate=request.get('last_plate'))
                info = merge_sliced(source,Path(request['combined']),swap,**settings)
                bundle = build_print_bundle(source,Path(request['combined']),Path(request['destination']),
                                            info['gcode_sha256'],**settings)
                if self.cancel.is_set():raise InterruptedError('PlateCycler batch preparation cancelled.')
                orca.host.ui.native_platecycler_publish(str(bundle['path']))
                return orca.ExecutionResult.success('')
            except Exception as error:
                return orca.ExecutionResult.failure(orca.PluginResult.RecoverableError,str(error))


    @orca.plugin
    class PlateCyclerPackage(orca.base):
        def register_capabilities(self):
            sweep_storage = local_registration_storage()
            if sweep_storage:
                start_session_sweep(sweep_storage)
            if hasattr(getattr(getattr(orca,'host',None),'ui',None),'native_platecycler_slice'):
                # Native preparation stays inside plugin-owned storage and uses
                # Orca's printer connection. No CLI/output-folder/LAN grants.
                orca.request_permissions(threading=True)
                orca.register_capability(PlateCycler)
                orca.register_capability(SliceForPlateCycler)
                orca.register_capability(SliceCurrentPlateForPlateCycler)
                orca.register_capability(PrintWithPlateCycler)
                orca.register_capability(BuildPlateCyclerBatch)
                return
            storage = local_registration_storage()
            preferences = read_preferences(storage / 'preferences.json') if storage else {}
            slicer = preferences.get('slicer') or find_slicer()
            root = session_job_path(storage) if storage else None
            process = [subprocess.list2cmdline(slicer_command(root / 'current-project.3mf', slicer, root))] if slicer and root else []
            lan = read_lan_settings(storage) if storage else None
            output_folder = default_output_folder(preferences)
            orca.request_permissions(
                fs_read=[],
                # 2.5 beta applies tree grants to read/write events; creation of
                # the directory and deletion of the staging file need exact grants.
                fs_readwrite=[str(output_folder), str(output_folder / '*'), str(output_stage_path(output_folder))],
                process=process, threading=True, network=[f"https://{lan['host']}"] if lan else [])
            orca.register_capability(PlateCycler)
            orca.register_capability(SliceForPlateCycler)
            orca.register_capability(PrintWithPlateCycler)
            orca.register_capability(BuildPlateCyclerBatch)
