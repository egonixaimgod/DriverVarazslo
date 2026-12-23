r"""Az Intel hangbusz (Smart Sound Technology) cseréje - tiszta függvények (12. fejezet).

A 7. generációtól az Intel laptopokban a hangvezérlőben DSP van. Kétféleképp működhet:
  - a Windows saját `hdaudbus.inf`-jén: a kodekek (Realtek, kijelzőhang) `HDAUDIO\FUNC_01&…` eszközök,
    a DSP-re kötött beépített mikrofon nem látszik;
  - az Intel `IntcAudioBus.inf`-jén: UGYANAZOK a kodekek `INTELAUDIO\FUNC_01&…` eszközként jelennek meg.
A gyártók (Realtek is) az utóbbira adnak friss drivert. A Windowsnak viszont nincs saját drivere az
`INTELAUDIO\` kodekre (a `hdaudio.inf` csak `HDAUDIO\`-t ismer), tehát a busz cseréje a kodek drivere
nélkül NÉMA GÉPET hagyna. Ezért a busz csak a kodekek csomagjával együtt mehet fel, és azok után.
Bizonyíték: docs/terep/kereso-katalogus-wu.md (grep: `hangbusz`)."""
import logging
import re

from app import win32

_DSP_RE = re.compile(r'^PCI\\VEN_8086&DEV_[0-9A-F]{4}&CC_(?:040380|0401)', re.IGNORECASE)
_CODEC_RE = re.compile(r'^HDAUDIO\\(FUNC_[0-9A-F]{2}&VEN_[0-9A-F]{4}&DEV_[0-9A-F]{4}(?:&SUBSYS_[0-9A-F]{8})?)',
                       re.IGNORECASE)


def is_dsp_controller(hwids):
    """Bekapcsolt DSP-jű Intel hangvezérlő-e (csak erre illik az Intel hangbusz-drivere)."""
    return any(_DSP_RE.match(h or '') for h in hwids or [])


def hda_codecs(nodes, controller_id):
    """A vezérlő jelenlévő `HDAUDIO\\` gyerekei. `None`, ha a vezérlő nincs a fában (nem tudjuk)."""
    ctrl = (controller_id or '').upper()
    if not any(n.get('present') and (n.get('id') or '').upper() == ctrl for n in nodes or []):
        return None
    return [n for n in nodes if n.get('present') and (n.get('parent') or '').upper() == ctrl
            and (n.get('id') or '').upper().startswith('HDAUDIO\\')]


def read_codecs(controller_id):
    """`hda_codecs` a valódi eszközfából; olvasási hibánál `None`."""
    try:
        return hda_codecs(win32.enumerate_device_nodes(), controller_id)
    except Exception as e:
        logging.warning(f"[AUDIOBUS] Az eszközfa nem olvasható: {e}", exc_info=True)
        return None


def _to_sst(hwid):
    return 'INTELAUDIO\\' + hwid.split('\\', 1)[1]


def twin_item(node, controller_id):
    """A kodek kereső-eleme úgy, ahogy az Intel hangbuszán fog látszani. A `only_class` miatt csak
    valódi hangdriver (MEDIA) jöhet szóba: egy Extension vagy SoftwareComponent csomag nem ad hangot."""
    hw = [_to_sst(h) for h in (node.get('hwids') or []) if h.upper().startswith('HDAUDIO\\')]
    pnp = _to_sst(node['id'])
    hw = hw or [pnp.rsplit('\\', 1)[0]]
    name = node.get('friendly') or node.get('desc') or 'Hangkártya'
    return {'id': hw[0], 'all_hwids': hw, 'pnp_id': pnp, 'cat': 'Hang', 'err_code': 28, 'generic_ok': False,
            'name': f'{name} (az Intel hangbuszhoz)', 'only_class': 'MEDIA', 'controller': controller_id}


def moved_codec(old_id, ids):
    """A `HDAUDIO\\` kodek új azonosítója az Intel hangbuszán, vagy `None`."""
    m = _CODEC_RE.match(old_id or '')
    if not m:
        return None
    prefix = 'INTELAUDIO\\' + m.group(1).upper()
    return next((i for i in ids or [] if i.upper().startswith(prefix)), None)


def codec_present_as(twin_id, ids):
    """Az előre kiszámolt `INTELAUDIO\\` azonosító tényleges példánya (a példány vége más lehet)."""
    prefix = (twin_id or '').upper().rsplit('\\', 1)[0] + '\\'
    return next((i for i in ids or [] if i.upper().startswith(prefix)), None)


def pair_filter(found, kihagyott):
    """A lánc „ezt már próbáltuk” szűrése után a busz és a kodekjei maradjanak együtt: a megmaradt
    busz kodekjei visszajönnek, a kiesett busz kodekjei kiesnek. Visszatérés: (found, kihagyott)."""
    kell = {p for h in found for p in h.get('needs_codecs') or []}
    vissza = [h for h in kihagyott if h.get('prestage') and (h.get('pnp_id') or '').upper() in kell]
    arva = [h for h in found if h.get('prestage') and (h.get('pnp_id') or '').upper() not in kell]
    if vissza or arva:
        logging.info(f"[AUDIOBUS] A hangbusz mellé visszatéve: {[h.get('name') for h in vissza]}; hangbusz nélkül "
                     f"fölösleges: {[h.get('name') for h in arva]}")
    return ([h for h in found if h not in arva] + vissza,
            [h for h in kihagyott if h not in vissza] + arva)
