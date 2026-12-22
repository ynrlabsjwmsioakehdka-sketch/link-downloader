"""覆盖测试只在专用空白 AVD 运行，绝不接受外部设备、账号或密钥。

python3 android/qa/emulator_update.py fetch     下载并验证正式 APK
python3 android/qa/emulator_update.py exercise  安装、启动与跨版本复验
"""
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET

PACKAGE = 'io.github.ynrlabsjwmsioakehdka.wanxiang'
SIMULATED = os.getenv('SIMULATED') == 'true'
STATE_FIXTURES = os.getenv('STATE_FIXTURES') == 'true'
INSTALL_ONLY = os.getenv('INSTALL_ONLY') == 'true'
LIVE_UPDATE = os.getenv('LIVE_UPDATE') == 'true'
if SIMULATED:
    PACKAGE += '.upgradeprobe'
ACTIVITY = PACKAGE + '/com.videodl.app.MainActivity'
DATA = '/data/user/0/' + PACKAGE
PIN = '75dc0d29cbacc3a4a76f6fe88c0f77046a8d2e8d6b78fa9f3f129ee4912545df'
OLD, NEW = os.getenv('BASELINE', ''), os.getenv('TARGET', '')
OUTPUT = Path('build/emulator-evidence')
TEMP = Path('build/emulator-cache')
TASK = 'QA retained batch'
PAUSED = 'QA paused task'
RECORD = 'QA retained history'
LOGIN = 'qa.invalid'


def run(*cmd, timeout=120, binary=False, data=None):
    result = subprocess.run(cmd, check=True, timeout=timeout, stdout=subprocess.PIPE, input=data)
    return result.stdout if binary else result.stdout.decode('utf8', 'replace').strip()


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def report(message):
    print(message, flush=True)
    for file in [OUTPUT / 'result.txt', Path(os.environ['GITHUB_STEP_SUMMARY'])]:
        with file.open('a', encoding='utf8') as f:
            print('- ' + message, file=f)


def asset(version):
    return TEMP / f'WanxiangDownloader-{version}-android.apk'


def fetch(version, build=''):
    path = asset(version)
    if build:
        require(re.fullmatch(r'[0-9]+', build), '工作流编号只能为数字')
        run('gh', 'run', 'download', build, '-n', 'approved-android', '-D', str(TEMP))
        manifest = (TEMP / 'SHA256SUMS-android.txt').read_text(encoding='utf8')
        expected = next(line.split()[0] for line in manifest.splitlines() if line.split()[-1] == path.name)
    else:
        tag = 'v' + version
        release = json.loads(run('gh', 'release', 'view', tag, '--json', 'assets,tagName,isDraft,isPrerelease'))
        require(release['tagName'] == tag and not release['isDraft'] and not release['isPrerelease'], tag)
        expected = next(a['digest'] for a in release['assets'] if a['name'] == path.name).removeprefix('sha256:')
        run('gh', 'release', 'download', tag, '-p', path.name, '-D', str(TEMP))
    require(hashlib.sha256(path.read_bytes()).hexdigest() == expected, f'{version} 摘要不同')
    info = run('apksigner', 'verify', '--verbose', '--print-certs', str(path))
    signers = re.findall(r'Signer #\d+ certificate SHA-256 digest: ([\da-f]{64})', info)
    require(signers == [PIN], '不匹配已发布的正式证书')
    report(f'{version} SHA256 {expected}，正式签名匹配，来源 ' + (f'任务 {build}' if build else 'GitHub Release'))


def adb(*args, **kwargs):
    return run('adb', '-s', 'emulator-5554', *args, **kwargs)


def shell(command, **kwargs):
    return adb('shell', command, **kwargs)


def wait(fn, note, seconds=60):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        value = fn()
        if value:
            return value
        time.sleep(1)
    raise RuntimeError('超时 ' + note)


def snapshot(name):
    image = adb('exec-out', 'screencap', '-p', binary=True)
    require(image.startswith(b'\x89PNG') and len(image) > 10000, '无有效截图')
    (OUTPUT / f'{name}.png').write_bytes(image)


def nodes():
    try:
        shell('rm -f /sdcard/view.xml && uiautomator dump /sdcard/view.xml', timeout=20)
        return list(ET.fromstring(shell('cat /sdcard/view.xml')).iter('node'))
    except (ET.ParseError, subprocess.SubprocessError):
        return []


def locate(value, seconds=30):
    return wait(lambda: next((n.attrib for n in nodes() if value in n.get('text', '')), None),
                f'界面未出现 {value}', seconds)


def click(value):
    tap(locate(value))


def tap(node):
    x, y, right, bottom = map(int, re.findall(r'\d+', node['bounds']))
    shell(f'input tap {(x + right) // 2} {(y + bottom) // 2}')


def start():
    def home():
        return any(n.get('package') == PACKAGE and ('粘贴' in n.get('text', '') or
                   'EditText' in n.get('class', '')) for n in nodes())

    # PackageManager reports the new version before the installation UI finishes.
    # Wait for the actual result screen so that it cannot cover a premature launch.
    if (SIMULATED or LIVE_UPDATE) and 'versionName=' + NEW in shell('dumpsys package ' + PACKAGE):
        def install_result():
            view = nodes()
            if any(n.get('package') == PACKAGE for n in view):
                return 'app'
            return next((n.attrib for n in view if n.get('package', '').endswith('packageinstaller')
                        and n.get('enabled') == 'true' and n.get('text', '').lower() in ('open', '打开')), None)

        if 'packageinstaller' in shell('dumpsys window | grep mCurrentFocus'):
            button = wait(install_result, '未看到安装器完成页', 60)
            if button != 'app':
                snapshot('probe-installed')
                x, y, right, bottom = map(int, re.findall(r'\d+', button['bounds']))
                shell(f'input tap {(x + right) // 2} {(y + bottom) // 2}')
                report('已在系统安装完成页点按打开')
                wait(home, '安装后首次进入应用', 90)
                return
    shell('am start -W -n ' + ACTIVITY)
    wait(home, '应用首页', 90)


def stop():
    shell('am force-stop ' + PACKAGE)


def install(version, replace=False):
    result = adb('install', *(['-r'] if replace else []), str(asset(version)), timeout=240)
    require('Success' in result, result)
    # 只给本次空白 AVD 的测试包授予普通通知权限。安装来源权限留给系统界面实测。
    if int(shell('getprop ro.build.version.sdk')) >= 33:
        shell('pm grant ' + PACKAGE + ' android.permission.POST_NOTIFICATIONS')
    dump = shell('dumpsys package ' + PACKAGE)
    require('versionName=' + version in dump, '安装版本不正确')
    code = int(re.search(r'versionCode=(\d+)', dump)[1])
    uid = shell('stat -c %u ' + DATA)
    require(uid.isdigit() and int(uid) >= 10000, '无效的应用 UID')
    report(f'Android 已安装 {version}，versionCode {code}，UID {uid}，覆盖安装 {replace}')
    if SIMULATED and STATE_FIXTURES and version == OLD:
        # Prepare the same persistent state before the simulated installer changes the package.
        seed(uid)
        (TEMP / 'marker.digest').write_text(verify(OLD), encoding='utf8')
        write_settings(uid, check_updates=True)
    return code, uid


def write_fixture(uid, path, data):
    # 只在一次性 AVD 中写入本测试生成的文件，保留 app 数据目录的 SELinux 标签。
    dest = DATA + '/' + path
    # Windows 下 adb shell 的标准输入会把数据库中的 CRLF 转为 LF。
    # 用文件传输协议写入，验收前核对每份样本，避免把传输损坏误报为升级丢失。
    with tempfile.TemporaryDirectory(dir=TEMP) as folder:
        source = Path(folder) / 'fixture'
        source.write_bytes(data)
        adb('push', str(source), dest)
    shell(f'chown {uid}:{uid} {dest} && chmod 600 {dest} && restorecon {dest}')
    require(hashlib.sha256(data).hexdigest() == shell(f'sha256sum {dest}').split()[0],
            f'写入测试样本后摘要不一致 {path}')


def read_fixture(path):
    return adb('exec-out', 'cat', DATA + '/' + path, binary=True)


def prefs(**values):
    root = ET.Element('map')
    for name, value in values.items():
        if isinstance(value, bool):
            ET.SubElement(root, 'boolean', name=name, value=str(value).lower())
        elif isinstance(value, int):
            ET.SubElement(root, 'int', name=name, value=str(value))
        else:
            ET.SubElement(root, 'string', name=name).text = value
    return ET.tostring(root, encoding='utf-8', xml_declaration=True)


def write_settings(uid, check_updates):
    write_fixture(uid, 'shared_prefs/settings.xml', prefs(
        nickname='QA-Upgrade', connections=5, auto_core_update=False, check_app_update=check_updates,
        show_tips=False, detect_clipboard=False))


def seed(uid):
    db = TEMP / 'seed.db'
    if INSTALL_ONLY:
        # An authentic schema with no pre-existing accounts. Never claim a login in this mode.
        sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
        from app.history import History
        History(str(db)).conn.close()
        shell(f'mkdir -p {DATA}/files && chown {uid}:{uid} {DATA}/files && restorecon {DATA}/files')
    else:
        start()
        wait(lambda: shell(f'if [ -s {DATA}/files/history.db ]; then echo yes; fi'), '首次初始化数据库', 120)
        time.sleep(3)
        stop()
        db.write_bytes(read_fixture('files/history.db'))
    with sqlite3.connect(db) as con:
        con.execute('INSERT INTO downloads(vkey,title,platform,uploader,url,quality,filepath,size,ts,kind) '
                    'VALUES(?,?,?,?,?,?,?,?,?,?)', ('qa:retained', RECORD, 'B站', 'QA',
                    'https://example.invalid/retained', '1080p', '', 512, time.time(), 'video'))
    con.close()
    write_fixture(uid, 'files/history.db', db.read_bytes())
    # 走旧登录文件的真实加密迁移逻辑。保留域名和测试标记均不对应任何账号。
    if not INSTALL_ONLY:
        write_fixture(uid, 'files/cookies/qa.invalid.txt',
                      b'# Netscape HTTP Cookie File\n.qa.invalid\tTRUE\t/\tTRUE\t2051222400\tqa_theme\tday\n')
    batches = [dict(id=312, provider='quark', title=TASK, url='https://example.invalid/qa',
                    saveDir='/sdcard/Download/WanxiangDownloader', taskIds=['qa-test-task'],
                    state='done', ts=int(time.time() * 1000))]
    batches.append({**batches[0], 'id': 313, 'title': PAUSED, 'state': 'active', 'taskIds': ['qa-test-paused']})
    tasks = [dict(id=b['taskIds'][0], provider=b['provider'], name=b['title'], saveDir=b['saveDir'],
                  createdAt=b['ts'], source={}, state={}, size=1048576,
                  downloaded=1048576 if b['state'] == 'done' else 262144,
                  status='completed' if b['state'] == 'done' else 'paused') for b in batches]
    shell(f'mkdir -p {DATA}/files/pan && chown {uid}:{uid} {DATA}/files/pan && restorecon {DATA}/files/pan')
    write_fixture(uid, 'files/pan/tasks.json', json.dumps({'tasks': tasks}).encode())
    shell(f'mkdir -p {DATA}/shared_prefs && chown {uid}:{uid} {DATA}/shared_prefs && restorecon {DATA}/shared_prefs')
    # A fully completed batch is intentionally retired at engine startup.
    # A mixed batch persists both the completed file and the paused transfer.
    batches = [dict(batches[0], state='active', taskIds=[t['id'] for t in tasks])]
    write_fixture(uid, 'shared_prefs/pan.xml', prefs(batches=json.dumps(batches)))
    write_settings(uid, check_updates=False)


def verify(version):
    shell('logcat -b crash -c')
    start()
    wait(lambda: shell(f'if [ -s {DATA}/files/cookies/qa.invalid.bin ]; then echo yes; fi'),
         '数字标记未经过 Keystore 加密')
    time.sleep(2)
    snapshot(version + '-home')
    # AVD 统一为 1080×2160、420 dpi，首页的菜单/任务图标没有 accessibility label。
    shell('input tap 1000 135')
    locate(TASK)
    if not SIMULATED and 'libpanengine.so' in shell('logcat -d -b crash -t 200'):
        report(f'{version} 模拟器 ARM 转译层报告网盘子进程异常，仅确认任务列表及落盘进度，未验证引擎实际续传')
    else:
        locate('已暂停')
        click('查看每个文件')
        locate(PAUSED)
        locate('完成')
        report(f'{version} 已在任务明细确认完成和暂停两种状态')
    snapshot(version + '-task')
    shell('input keyevent BACK')
    start()
    shell('input tap 80 135')
    click('设置')
    click('后台与网站登录')
    locate(LOGIN)
    snapshot(version + '-login')
    stop()
    db = TEMP / f'{version}.db'
    db.write_bytes(read_fixture('files/history.db'))
    with sqlite3.connect(db) as con:
        require(con.execute('PRAGMA integrity_check').fetchone() == ('ok',), '历史数据库异常')
        require(con.execute("SELECT title,quality FROM downloads WHERE vkey='qa:retained'").fetchall() ==
                [(RECORD, '1080p')], '历史记录丢失')
    con.close()
    settings = ET.fromstring(read_fixture('shared_prefs/settings.xml'))
    require(settings.findtext("string[@name='nickname']") == 'QA-Upgrade' and
            settings.find("int[@name='connections']").get('value') == '5', '设置丢失')
    batches = json.loads(ET.fromstring(read_fixture('shared_prefs/pan.xml')).findtext("string[@name='batches']"))
    expected = [(['qa-test-task', 'qa-test-paused'], 'active')]
    require([(b['taskIds'], b['state']) for b in batches] == expected, '任务信息变化')
    tasks = json.loads(read_fixture('files/pan/tasks.json'))['tasks']
    require({t['id']: (t['status'], t['downloaded']) for t in tasks} == {
        'qa-test-task': ('completed', 1048576), 'qa-test-paused': ('paused', 262144)}, '已暂停或已完成任务进度变化')
    require(shell(f'if [ ! -e {DATA}/files/cookies/qa.invalid.txt ]; then echo encrypted; fi') == 'encrypted',
            '明文测试标记未清理')
    digest = shell(f'sha256sum {DATA}/files/cookies/qa.invalid.bin').split()[0]
    require(re.fullmatch(r'[0-9a-f]{64}', digest), '密文摘要不可用')
    report(f'{version} 首页、历史下载行、已完成与暂停任务及保存进度、设置可用，测试域名经应用加密后在登录页可识别')
    return digest


def open_about(version):
    shell('input tap 80 135')
    click('设置')
    locate('后台与网站登录')
    shell('input swipe 550 1630 550 650 400')
    click('关于')
    return locate('万象下载器 ' + version)


def live_install(uid):
    """Drive the public APK and compare the downloaded bytes with the signed GitHub asset."""
    write_settings(uid, check_updates=True)
    start()
    notice = '新版本 ' + NEW
    try:
        banner = locate(notice, seconds=75)
    except RuntimeError:
        # The app intentionally suppresses startup lookup failures. Use the same
        # manual About entry a user would tap, so failures have a visible reason.
        report('首页未显示新版本，改由设置中的关于页发起联网检查')
        row = open_about(OLD)
        for attempt in range(3):
            tap(row)
            try:
                locate('下载并安装', seconds=32)
                report('手动检查已打开更新弹窗')
                break
            except RuntimeError:
                snapshot(f'live-check-{attempt}')
                row = locate('万象下载器 ' + OLD)
                print('检查结果', row['text'][:180], flush=True)
                if attempt == 2:
                    raise
                time.sleep(5)
    else:
        tap(banner)
        report('从首页版本提示进入更新弹窗')
    locate('下载并安装')
    snapshot('live-prompt')
    click('下载并安装')
    snapshot('live-download')

    def permission_switch():
        return next((n.attrib for n in nodes() if n.get('package') == 'com.android.settings'
                     and n.get('checkable') == 'true'), None)

    button = wait(permission_switch, '未进入安装来源授权页', 200)
    snapshot('live-permission')
    require(button.get('checked') == 'false', '预期安装来源权限初始关闭')
    apk = asset(NEW)
    sha = hashlib.sha256(apk.read_bytes()).hexdigest()
    require(shell(f'sha256sum {DATA}/cache/app-updates/ready/{apk.name}').split()[0] == sha,
            '应用实际下载的 APK 摘要与正式发布文件不同')
    report(f'正式 {OLD} 通过应用内 GitHub 检查下载 {NEW}，安装前缓存 SHA256 与正式包一致')
    tap(button)
    wait(lambda: (permission_switch() or {}).get('checked') == 'true', '未授权')
    shell('input keyevent BACK')

    def installer_button():
        return next((n.attrib for n in nodes() if n.get('package', '').endswith('packageinstaller')
                     and n.get('enabled') == 'true' and n.get('text', '').lower() in ('update', '更新')), None)

    confirm = wait(installer_button, '未出现系统更新确认')
    snapshot('live-confirm')
    tap(confirm)
    wait(lambda: 'versionName=' + NEW in shell('dumpsys package ' + PACKAGE), '未更新到预期版本', 140)
    installed = shell('pm path ' + PACKAGE).splitlines()[0].removeprefix('package:')
    require(installed.startswith('/data/app/') and installed.endswith('/base.apk'), '未找到正式安装文件')
    require(shell(f'sha256sum "{installed}"').split()[0] == sha, '安装后的 APK 不匹配')
    start()
    snapshot('live-upgraded')
    stop()
    dump = shell('dumpsys package ' + PACKAGE)
    code = int(re.search(r'versionCode=(\d+)', dump)[1])
    report(f'系统确认后新版首页可用，versionCode {code}。仅首次安装旧包使用 ADB')
    return code, shell('stat -c %u ' + DATA)


def check_footprint():
    """Before any code from the newer APK has had the chance to rewrite these files."""
    result = {}
    for name in ('files/history.db', 'shared_prefs/pan.xml', 'shared_prefs/settings.xml', 'files/pan/tasks.json'):
        raw = read_fixture(name)
        require(raw, f'{name} 为空')
        result[name] = hashlib.sha256(raw).hexdigest()
    return result


def observe_launch(version):
    shell('logcat -b crash -c')
    shell('am start -W -n ' + ACTIVITY)
    time.sleep(12)
    foreground = any(n.get('package') == PACKAGE for n in nodes())
    snapshot(version + '-launch')
    crash = shell('logcat -d -b crash -t 250')
    app_failure = ('>>> ' + PACKAGE + ' <<<' in crash or 'Process: ' + PACKAGE in crash)
    engine_failure = 'libpanengine.so' in crash
    report(f'{version} 启动后前台窗口属于本应用 {foreground}，主进程异常 {app_failure}，网盘子进程异常 {engine_failure}')
    if app_failure or engine_failure:
        print(crash[-6000:])
    stop()


def exercise():
    require(shell('getprop ro.kernel.qemu') == '1' or shell('getprop ro.boot.qemu') == '1', '禁止使用实机')
    require(adb('emu', 'avd', 'name').splitlines()[0].strip() == 'wx_qa', '只允许本任务的 AVD')
    require(PACKAGE not in shell('pm list packages ' + PACKAGE), '必须使用全新 AVD')
    abis = shell('getprop ro.product.cpu.abilist')
    report(f'Android {shell("getprop ro.build.version.release")} Google APIs，ABI {abis}，native bridge ' + shell('getprop ro.dalvik.vm.native.bridge'))
    require(('x86_64' if SIMULATED else 'arm64-v8a') in abis, '系统镜像未提供 arm64-v8a 转译，拒绝替换为其他 APK')
    adb('root')
    adb('wait-for-device', timeout=60)
    require(shell('id -u') == '0', '需要 Google APIs userdebug 模拟器写入测试样本')
    shell('wm size 1080x2160; wm density 420; input keyevent KEYCODE_WAKEUP; wm dismiss-keyguard')
    for name in ('window_animation_scale', 'transition_animation_scale', 'animator_duration_scale'):
        shell('settings put global ' + name + ' 0')
    try:
        if SIMULATED:
            import installer_probe
            installer_probe.scenario()
            if STATE_FIXTURES:
                require(verify(NEW) == (TEMP / 'marker.digest').read_text(encoding='utf8'),
                        '系统安装器更新后独立包加密状态发生变化')
                report('QA 应用经系统安装器更新后，登录域名仍可解密，持久化数据逐项一致')
            return
        code, uid = install(OLD)
        if INSTALL_ONLY:
            report('独立正式包安装验证。启动仅记录现象，未验证登录解密、媒体播放与下载续传')
            observe_launch(OLD)
            seed(uid)
            saved = check_footprint()
            if NEW:
                code2, uid2 = install(NEW, replace=True)
                require(uid2 == uid and code2 > code, '覆盖安装 UID 或版本号错误')
                require(check_footprint() == saved, '正式包更新后私有数据发生变化')
                report('系统完成原包覆盖，UID 及历史库、两项设置与网盘任务文件 SHA256 完全一致')
                observe_launch(NEW)
            return
        seed(uid)
        marker = verify(OLD)
        if NEW:
            code2, uid2 = live_install(uid) if LIVE_UPDATE else install(NEW, replace=True)
            require(uid2 == uid and code2 > code, '覆盖后 UID 变化或版本号未递增')
            require(verify(NEW) == marker, '升级后登录占位数据发生变化')
            report('覆盖前后 UID 和加密标记一致，实际测试未登录第三方账号、未恢复传输中的任务')
            dump = shell('dumpsys package ' + PACKAGE)
            require('android.permission.REQUEST_INSTALL_PACKAGES' in dump and PACKAGE + '.updates' in dump,
                    '缺少安装权限或 FileProvider')
            if LIVE_UPDATE:
                report('已由原版客户端完成联网更新，未使用 adb install -r')
                return
            shell('am start -W -a android.settings.MANAGE_UNKNOWN_APP_SOURCES -d package:' + PACKAGE)
            wait(lambda: any(n.get('package') == 'com.android.settings' for n in nodes()), '未知来源设置')
            snapshot(NEW + '-permission')
            report('已验证系统安装来源设置可见。本项覆盖由 adb install -r 执行，未代替应用内安装测试')
    except Exception:
        snapshot('failure')
        print('Visible UI:', [n.get('text') for n in nodes() if n.get('text')][:30])
        print(shell('logcat -d -b crash -t 50'))
        raise


if __name__ == '__main__':
    require(os.getenv('GITHUB_ACTIONS') == 'true' and os.getenv('RUNNER_ENVIRONMENT') == 'github-hosted',
            '仅限一次性 GitHub 托管 runner')
    for value in ([OLD, NEW] if NEW else [OLD]):
        require(re.fullmatch(r'\d+\.\d+\.\d+', value), '非法版本号')
    require(not (SIMULATED and INSTALL_ONLY), '正式包安装验证不能使用模拟包')
    require(not LIVE_UPDATE or (NEW and not (SIMULATED or INSTALL_ONLY or os.getenv('CANDIDATE_RUN'))),
            '应用内实测只允许使用已发布的新旧正式版')
    TEMP.mkdir(parents=True, exist_ok=True)
    OUTPUT.mkdir(parents=True, exist_ok=True)
    if sys.argv[1:] == ['fetch']:
        fetch(OLD)
        if NEW:
            fetch(NEW, os.getenv('CANDIDATE_RUN'))
    elif sys.argv[1:] == ['exercise']:
        exercise()
    else:
        raise SystemExit('fetch | exercise')
