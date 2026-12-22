"""Kér-e a gép jelszót/PIN-t a következő bejelentkezéskor? (2026-12-22, explicit user decision)

MIÉRT: az 1 kattintásos fix folytató feladata bejelentkezéskor indul (`AtLogOn`). Jelszavas gépen
a lánc minden újraindítás után a bejelentkező képernyőn áll, amíg valaki be nem lép - a technikus
pedig közben azt hiszi, hogy dolgozik. Terep (Dóra_PC, 2026-11-28): az első újraindítás után a gép
1062 mp-ig futott, mire a program elindult.

CSAK FIGYELMEZTETÉS: nem állít be automatikus bejelentkezést, nem nyúl jelszóhoz, nem tilt semmit.
A nemtudás nem tény: ami nem dönthető el, arra `asks=None` a válasz.
"""
import ctypes
import logging
import os
import winreg
from ctypes import wintypes

_WINLOGON = r'SOFTWARE\Microsoft\Windows NT\CurrentVersion\Winlogon'
_NGC_PIN = r'SOFTWARE\Microsoft\Windows\CurrentVersion\Authentication\LogonUI\NgcPin\Credentials'

# A próbabelépés egy sikertelen kísérletnek számít a fiók-zárolásnál: ennél szigorúbb zárolási
# küszöbnél nem futtatjuk (a Windows 11 alapértéke 10).
MIN_LOCKOUT_THRESHOLD = 5

_cache = {}


def decide_logon_prompt(f):
    """A tényekből a döntés: {'asks': True/False/None, 'why': szöveg}. Tiszta függvény."""
    if (f.get('auto_logon') and f.get('auto_logon_count') is None
            and (f.get('auto_logon_user') or '').strip().lower() == (f.get('user') or '').strip().lower()):
        return {'asks': False, 'why': 'automatikus bejelentkezés van beállítva'}
    if f.get('domain'):
        return {'asks': True, 'why': 'tartományi fiók'}
    if f.get('internet_identity'):
        return {'asks': True, 'why': 'Microsoft-fiók'}
    if f.get('pin'):
        return {'asks': True, 'why': 'PIN van beállítva'}
    if f.get('blank_password') is False:
        return {'asks': True, 'why': 'jelszó van a fiókon'}
    if f.get('blank_password') and f.get('enabled_users') == 1:
        return {'asks': False, 'why': 'egyetlen fiók van, jelszó nélkül'}
    if f.get('blank_password'):
        # Több fióknál a Windows a fiókválasztó képernyőn állhat meg - ezt nem mértük.
        return {'asks': None, 'why': 'a fióknak nincs jelszava, de több fiók is van a gépen'}
    return {'asks': None, 'why': 'nem megállapítható'}


def warning_text(state):
    """A figyelmeztetés szövege (GUI, CLI, folyamatnapló közös); üres, ha nem biztos, hogy kér."""
    if (state or {}).get('asks') is not True:
        return ''
    return (f"Ez a gép bejelentkezéskor jelszót vagy PIN-t kér ({state['why']}). A fix többször újraindítja a "
            f"gépet, és minden újraindítás után megáll, amíg valaki be nem lép. Ha felügyelet nélkül hagynád, "
            f"előbb állíts be automatikus bejelentkezést, különben lépj be kézzel minden újraindítás után.")


def _reg_value(path, name):
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path, 0,
                            winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as k:
            return winreg.QueryValueEx(k, name)[0]
    except FileNotFoundError:
        return None


class _USER_INFO_24(ctypes.Structure):
    _fields_ = [('internet_identity', wintypes.BOOL), ('flags', wintypes.DWORD),
                ('provider', wintypes.LPWSTR), ('principal', wintypes.LPWSTR), ('sid', ctypes.c_void_p)]


class _USER_INFO_1(ctypes.Structure):
    _fields_ = [('name', wintypes.LPWSTR), ('password', wintypes.LPWSTR), ('age', wintypes.DWORD),
                ('priv', wintypes.DWORD), ('home', wintypes.LPWSTR), ('comment', wintypes.LPWSTR),
                ('flags', wintypes.DWORD), ('script', wintypes.LPWSTR)]


def _internet_identity(net, user):
    """(Microsoft-fiókhoz kötött-e, a fiók SID-je szövegként); (None, '') ha nem olvasható."""
    buf = ctypes.c_void_p()
    if net.NetUserGetInfo(None, user, 24, ctypes.byref(buf)) != 0:
        return None, ''
    try:
        info = ctypes.cast(buf, ctypes.POINTER(_USER_INFO_24)).contents
        sid, text = '', wintypes.LPWSTR()
        if info.sid and ctypes.WinDLL('advapi32').ConvertSidToStringSidW(
                ctypes.c_void_p(info.sid), ctypes.byref(text)):
            sid = text.value or ''
            ctypes.windll.kernel32.LocalFree(ctypes.cast(text, ctypes.c_void_p))
        return bool(info.internet_identity), sid
    finally:
        net.NetApiBufferFree(buf)


def _enabled_user_count(net):
    """Hány engedélyezett helyi fiók van; None, ha a lista nem olvasható (vagy nem teljes)."""
    buf, read, total = ctypes.c_void_p(), wintypes.DWORD(), wintypes.DWORD()
    rc = net.NetUserEnum(None, 1, 2, ctypes.byref(buf), 0xFFFFFFFF,
                         ctypes.byref(read), ctypes.byref(total), None)
    try:
        if rc != 0:
            return None
        arr = ctypes.cast(buf, ctypes.POINTER(_USER_INFO_1 * read.value)).contents if read.value else []
        return sum(1 for u in arr if not u.flags & 0x2)      # UF_ACCOUNTDISABLE
    finally:
        if buf:
            net.NetApiBufferFree(buf)


def _pin_set(sid):
    """Van-e PIN a fiókhoz; None, ha a SID nem ismert."""
    if not sid:
        return None
    try:
        winreg.CloseKey(winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, _NGC_PIN + '\\' + sid, 0,
                                       winreg.KEY_READ | winreg.KEY_WOW64_64KEY))
        return True
    except FileNotFoundError:
        return False


def _read_basic_facts():
    """A belépési próba NÉLKÜL olvasható tények a mostani felhasználóról (a folytató feladat is
    ennek a felhasználónak a nevében indul: `common.logon_task_ps`)."""
    user = os.environ.get('USERNAME', '')
    net = ctypes.WinDLL('netapi32')
    count = _reg_value(_WINLOGON, 'AutoLogonCount')
    identity, sid = _internet_identity(net, user)
    computer = os.environ.get('COMPUTERNAME', '')
    domain = os.environ.get('USERDOMAIN', '')
    return {'user': user,
            'auto_logon': str(_reg_value(_WINLOGON, 'AutoAdminLogon') or '0').strip() == '1',
            'auto_logon_user': str(_reg_value(_WINLOGON, 'DefaultUserName') or ''),
            'auto_logon_count': count,
            'domain': bool(domain and computer and domain.lower() != computer.lower()),
            'internet_identity': identity,
            'pin': _pin_set(sid),
            'blank_password': None,
            'enabled_users': _enabled_user_count(net)}


def _lockout_threshold():
    """A fiók-zárolás küszöbe (0 = nincs zárolás); None, ha nem olvasható."""
    class _MODALS_3(ctypes.Structure):
        _fields_ = [('duration', wintypes.DWORD), ('window', wintypes.DWORD), ('threshold', wintypes.DWORD)]
    net, buf = ctypes.WinDLL('netapi32'), ctypes.c_void_p()
    if net.NetUserModalsGet(None, 3, ctypes.byref(buf)) != 0:
        return None
    try:
        return ctypes.cast(buf, ctypes.POINTER(_MODALS_3)).contents.threshold
    finally:
        net.NetApiBufferFree(buf)


def _blank_password_probe(user):
    """Üres-e a helyi fiók jelszava: True / False / None (nem eldönthető).

    EGY hálózati típusú belépési próba üres jelszóval: a Windows az üres jelszavú fiókot 1327-tel
    (ERROR_ACCOUNT_RESTRICTION) utasítja el, a jelszavasat 1326-tal (ERROR_LOGON_FAILURE). A próba a
    zárolási számlálóban egy sikertelen kísérlet, ezért programfutásonként legfeljebb egyszer megy,
    és szigorú zárolási küszöbnél egyszer sem."""
    threshold = _lockout_threshold()
    if threshold is None or 0 < threshold < MIN_LOCKOUT_THRESHOLD:
        logging.info(f"[LOGON] Belépési próba kihagyva (zárolási küszöb: {threshold}).")
        return None
    adv = ctypes.WinDLL('advapi32', use_last_error=True)
    adv.LogonUserW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.LPCWSTR,
                               wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    token = wintypes.HANDLE()
    if adv.LogonUserW(user, '.', '', 3, 0, ctypes.byref(token)):      # LOGON32_LOGON_NETWORK
        ctypes.windll.kernel32.CloseHandle(token)
        return True
    err = ctypes.get_last_error()
    logging.info(f"[LOGON] Üres jelszavú belépési próba eredménye: {err}")
    return {1327: True, 1326: False}.get(err)


def logon_prompt_state():
    """{'asks': True/False/None, 'why': …} a mostani felhasználóra. Programfutásonként egyszer mér."""
    if 'state' not in _cache:
        facts = _read_basic_facts()
        state = decide_logon_prompt(facts)
        if state['asks'] is None and facts.get('user'):
            facts['blank_password'] = _blank_password_probe(facts['user'])
            state = decide_logon_prompt(facts)
        # A felhasználónév nem kerül a naplóba (az a Drive-ra is feltöltődik).
        shown = {k: v for k, v in facts.items() if k not in ('user', 'auto_logon_user')}
        logging.info(f"[LOGON] Kér-e jelszót a gép bejelentkezéskor: {state['asks']} ({state['why']}) - {shown}")
        _cache['state'] = state
    return dict(_cache['state'])
