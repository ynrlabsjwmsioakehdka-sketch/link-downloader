"""Temporary current-user proxy and constrained certificate lease on Windows.

Activation is opt-in. A separate watchdog restores state on process death or
after fifteen minutes, and restoration never overwrites a subsequently changed
proxy setting.
"""
import ctypes
import json
import os
import secrets
import ssl
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit

REG_PATH = r'Software\Microsoft\Windows\CurrentVersion\Internet Settings'


def _run(args):
    result = subprocess.run(args, capture_output=True, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0), timeout=20)
    if result.returncode:
        raise OSError('Windows 证书操作失败（代码 %s）' % result.returncode)


def _notify():
    wininet = ctypes.windll.Wininet
    wininet.InternetSetOptionW(None, 39, None, 0)
    wininet.InternetSetOptionW(None, 37, None, 0)


def remove_capture_certificate(thumbprint):
    """Remove our exact current-user certificate without a hidden Root UI.

    Windows documents this physical store under SystemCertificates. Deleting
    this single leaf key is idempotent; no other certificates are enumerated.
    """
    import re
    import winreg
    if not re.fullmatch('[0-9A-F]{40}', thumbprint):
        raise ValueError('证书标识无效')
    key = r'Software\Microsoft\SystemCertificates\Root\Certificates' + chr(92) + thumbprint
    try:
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, key)
    except FileNotFoundError:
        pass


def restore_state(path):
    import winreg
    path = Path(path)
    if not path.exists():
        return
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except FileNotFoundError:
        return
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, REG_PATH, 0, winreg.KEY_READ | winreg.KEY_SET_VALUE) as key:
        try:
            current = winreg.QueryValueEx(key, 'ProxyServer')[0]
        except FileNotFoundError:
            current = ''
        if current == data['ours']:
            for name, old in data['previous'].items():
                if old is None:
                    try:
                        winreg.DeleteValue(key, name)
                    except FileNotFoundError:
                        pass
                else:
                    winreg.SetValueEx(key, name, 0, old[1], old[0])
            _notify()
    thumbprint = data['thumbprint']
    if not __import__('re').fullmatch('[0-9A-F]{40}', thumbprint):
        raise ValueError('证书标识无效')
    remove_capture_certificate(thumbprint)
    path.unlink(missing_ok=True)


def watchdog(state_path, parent_pid):
    kernel = ctypes.windll.kernel32
    kernel.OpenProcess.restype = ctypes.c_void_p
    kernel.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_bool, ctypes.c_ulong]
    kernel.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
    kernel.CloseHandle.argtypes = [ctypes.c_void_p]
    handle = kernel.OpenProcess(0x00100000, False, int(parent_pid))
    path = Path(state_path)
    try:
        while path.exists():
            try:
                data = json.loads(path.read_text(encoding='utf-8'))
            except FileNotFoundError:
                break
            if time.time() >= data['expires'] or not handle or kernel.WaitForSingleObject(handle, 1000) == 0:
                restore_state(path)
                break
    finally:
        if handle:
            kernel.CloseHandle(handle)


class WindowsCaptureLease:
    def __init__(self, hosts):
        if os.name != 'nt':
            raise ValueError('微信采集模式目前需要 Windows')
        import winreg
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import rsa
        from cryptography.x509.oid import NameOID
        self.hosts = hosts
        self.token = secrets.token_hex(24)
        self.directory = Path(tempfile.gettempdir()) / 'material-downloader' / ('capture-' + self.token)
        self.directory.mkdir(parents=True)
        self.state_path = self.directory / 'restore.json'
        self.contexts = {}
        self.upstream = ''
        self.previous = {}
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, REG_PATH) as key:
            for name in ('ProxyEnable', 'ProxyServer'):
                try:
                    self.previous[name] = winreg.QueryValueEx(key, name)
                except FileNotFoundError:
                    self.previous[name] = None
            try:
                if winreg.QueryValueEx(key, 'AutoConfigURL')[0]:
                    raise ValueError('当前使用自动代理脚本，请先在系统中手动切换后再启动采集')
            except FileNotFoundError:
                pass
        if self.previous['ProxyEnable'] and self.previous['ProxyEnable'][0]:
            raw = self.previous['ProxyServer'][0] if self.previous['ProxyServer'] else ''
            if ';' in raw or '=' in raw:
                mapping = dict(v.split('=', 1) for v in raw.split(';') if '=' in v)
                raw = mapping.get('https') or mapping.get('http') or ''
            if raw:
                self.upstream = raw if '://' in raw else 'http://' + raw
                parsed = urlsplit(self.upstream)
                if parsed.scheme != 'http' or parsed.username or parsed.password:
                    raise ValueError('采集模式暂不支持当前上游代理类型')
        self.ca_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        now = datetime.now(timezone.utc)
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'Material Downloader Temporary Capture ' + self.token[:8])])
        self.ca = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
                   .public_key(self.ca_key.public_key()).serial_number(x509.random_serial_number())
                   .not_valid_before(now - timedelta(minutes=5)).not_valid_after(now + timedelta(hours=1))
                   .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
                   .add_extension(x509.KeyUsage(False, False, False, False, False, True, True, False, False), critical=True)
                   .add_extension(x509.SubjectKeyIdentifier.from_public_key(self.ca_key.public_key()), critical=False)
                   .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(self.ca_key.public_key()), critical=False)
                   .add_extension(x509.NameConstraints([x509.DNSName(h) for h in sorted(hosts)], None), critical=True)
                   .sign(self.ca_key, hashes.SHA256()))
        self.thumbprint = self.ca.fingerprint(hashes.SHA1()).hex().upper()
        self.cert_path = self.directory / 'temporary-ca.cer'
        self.cert_path.write_bytes(self.ca.public_bytes(serialization.Encoding.DER))

    def context(self, host):
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import rsa
        from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
        if host not in self.hosts:
            raise ValueError('域名不在采集范围内')
        if host in self.contexts:
            return self.contexts[host]
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        now = datetime.now(timezone.utc)
        cert = (x509.CertificateBuilder().subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, host)]))
                .issuer_name(self.ca.subject).public_key(key.public_key()).serial_number(x509.random_serial_number())
                .not_valid_before(now - timedelta(minutes=5)).not_valid_after(now + timedelta(hours=1))
                .add_extension(x509.SubjectAlternativeName([x509.DNSName(host)]), critical=False)
                .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
                .add_extension(x509.KeyUsage(True, False, True, False, False, False, False, False, False), critical=True)
                .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
                .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(self.ca_key.public_key()), critical=False)
                .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
                .sign(self.ca_key, hashes.SHA256()))
        cert_path = self.directory / (host + '.pem')
        key_path = self.directory / (host + '.key')
        cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
        # The leaf key exists only for SSLContext.load_cert_chain, then is removed.
        key_path.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                               serialization.NoEncryption()))
        try:
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.load_cert_chain(str(cert_path), str(key_path))
            ctx.set_alpn_protocols(['http/1.1'])
            self.contexts[host] = ctx
            return ctx
        finally:
            key_path.unlink(missing_ok=True)

    def activate(self, port, expires):
        import winreg
        ours = '127.0.0.1:' + str(port)
        data = {'ours': ours, 'previous': self.previous, 'thumbprint': self.thumbprint, 'expires': expires}
        self.state_path.write_text(json.dumps(data), encoding='utf-8')
        try:
            _run(['certutil', '-user', '-addstore', 'Root', str(self.cert_path)])
            if getattr(sys, 'frozen', False):
                command = [sys.executable, '--capture-watchdog', str(self.state_path), str(os.getpid())]
            else:
                command = [sys.executable, str(Path(__file__).resolve().parent.parent / 'main.py'),
                           '--capture-watchdog', str(self.state_path), str(os.getpid())]
            subprocess.Popen(command, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, REG_PATH, 0, winreg.KEY_SET_VALUE) as key:
                winreg.SetValueEx(key, 'ProxyServer', 0, winreg.REG_SZ, ours)
                winreg.SetValueEx(key, 'ProxyEnable', 0, winreg.REG_DWORD, 1)
            _notify()
        except Exception:
            self.restore()
            raise

    def restore(self):
        restore_state(self.state_path)
