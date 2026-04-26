"""
Service KoBoToolbox — Formulaire 1 : DEMANDE CRÉATION MARCHAND

Particularité : le formulaire a plusieurs versions et les champs sont renvoyés
soit à plat (anciennes versions), soit préfixés par leur groupe.

Évolutions de structure :
    v1-v8  (avant 2026-04-15) : champs plats, equipes = "1"/"2"
    v9+    (2026-04-15+)      : identification_agent/agent_equipe = "Mixx"/"Top Image"
    vN+    (nouveau formulaire awzGmhy3jLKx8VQuWZs4CL) :
              - pieces_jointes_1..6 → groupe pieces_jointes/pieces_jointes_*
              - photo               → contact_localisation/photo
              - agent_numero        → nouveau calculate dans identification_agent
"""
import logging
import threading
import requests
from datetime import datetime
from django.conf import settings
from django.core.cache import cache

logger = logging.getLogger('dashboard')

_CACHE_ROWS = 'kobo_marchand_rows'
_CACHE_TIME = 'kobo_marchand_cached_at'

_mem_rows: list | None = None
_mem_time: str | None = None
_last_error: str | None = None
_fetch_lock = threading.Lock()
_fetch_event = threading.Event()

HEADERS = lambda: {
    'Authorization': f"Token {settings.KOBO_API_TOKEN}",
    'Accept': 'application/json',
}

TYPE_STRUCTURE_MAP = {
    '1': 'SUPER MARCHE', '2': 'PHARMACIE',
    '3': 'RESTAURANT',   '4': 'COMMERCE',
}
PROFIL_MAP = {'1': 'ALLEGE', '2': 'CLASSIQUE'}
PIECES_MAP = {'1': 'NINEA seul', '2': 'RCCM seul', '3': 'NINEA + RCCM'}
REGION_MAP = {
    'dakar': 'Dakar', 'ziguinchor': 'Ziguinchor', 'diourbel': 'Diourbel',
    'saint_louis': 'Saint-Louis', 'tambacounda': 'Tambacounda',
    'kaolack': 'Kaolack', 'thies': 'Thiès', 'louga': 'Louga',
    'fatick': 'Fatick', 'kolda': 'Kolda', 'matam': 'Matam',
    'kaffrine': 'Kaffrine', 'kedougou': 'Kédougou', 'sedhiou': 'Sédhiou',
}
EQUIPE_CODE_MAP = {'1': 'Mixx', '2': 'Top Image'}
EQUIPE_NORMALIZE = {
    'mixx': 'Mixx', 'MIXX': 'Mixx', 'Mixx': 'Mixx',
    'top image': 'Top Image', 'TOP IMAGE': 'Top Image', 'Top image': 'Top Image',
    'Top Image': 'Top Image',
}

IMAGE_FIELDS = {
    'pieces_jointes_1': 'Contrat',
    'pieces_jointes_2': 'Recto CNI',
    'pieces_jointes_3': 'Verso CNI',
    'pieces_jointes_4': 'NINEA',
    'pieces_jointes_5': 'RCCM',
    'pieces_jointes_6': "Justificatif d'adresse",
    'photo':            'Photo établissement',
}

LABELS = {
    'date_remontee_marchand':  'Date',
    'num_marchand_pull':       'Numero_marchand',
    'equipe':                  'EQUIPE',
    'num_agent':               'N° Agent',
    'agent_nom_prenom':        'Agent (Nom & Prénom)',
    'agent_id':                'ID Agent',
    'team':                    'Team',
    'nom_structure_marchand':  'NOM STRUCTURE MARCHAND',
    'type_structure_marchand': 'TYPE DE STRUCTURE MARCHAND',
    'profil_marchand':         'PROFIL MARCHAND',
    'contrat_url':             'CONTRAT',
    'recto_cni_url':           'RECTO CNI',
    'verso_cni_url':           'VERSO CNI',
    'ninea_url':               'NINEA',
    'rccm_url':                'RCCM',
    'justif_adresse_url':      "Justificatifs d'adresse",
    'numero_gerant':           'CONTACT GERANT',
    'email_gerant':            'EMAIL GERANT',
    'region':                  'Sélectionnez la région',
    'departement':             'Sélectionnez le département',
    'adresse':                 'ADRESSE',
    'photo_etablissement_url': 'PHOTO ETABLISSEMENT',
    'nom_prenom_cni':          'Nom/Prénom (CNI)',
    'cni_passeport':           'CNI / Passeport',
    'pieces_dispos':           'Pièces disponibles',
    'ninea':                   'NINEA',
    'rccm':                    'RCCM',
    'latitude':                'Latitude',
    'longitude':               'Longitude',
    'traitement':              'Traitement',
    'raison_rejet':            'Raison échec',
}


# ── Helpers ──────────────────────────────────────────────────────

def _pick(sub, *keys):
    """Retourne la première valeur non vide parmi les clés demandées."""
    for k in keys:
        v = sub.get(k)
        if v not in (None, ''):
            return v
    return ''


def _decode_gps(sub):
    raw = _pick(sub, 'coordonnee_gps', 'contact_localisation/coordonnee_gps')
    if raw:
        parts = str(raw).split()
        if len(parts) >= 2:
            try:
                return float(parts[0]), float(parts[1])
            except (ValueError, TypeError):
                pass
    geo = sub.get('_geolocation')
    if geo and len(geo) == 2:
        try:
            return float(geo[0]), float(geo[1])
        except (TypeError, ValueError):
            pass
    return None, None


def _build_att_index(sub):
    idx = {}
    for att in (sub.get('_attachments') or []):
        fname = att.get('filename', '') or ''
        basename = fname.rsplit('/', 1)[-1]
        if basename:
            idx[basename] = att
    return idx


def _field_image(sub, field_short, att_idx):
    """
    Retourne {filename, download_url} pour un champ image.
    Tente la version à plat et la version préfixée du groupe.
    """
    raw = _pick(
        sub,
        field_short,
        f'pieces_jointes/{field_short}',
        f'contact_localisation/{field_short}',
    )
    if not raw:
        return {'filename': '', 'download_url': ''}
    basename = str(raw).rsplit('/', 1)[-1]
    att = att_idx.get(basename, {})
    return {'filename': basename, 'download_url': att.get('download_url', '')}


def _extract_named_images(sub):
    att_idx = _build_att_index(sub)
    images = []
    for field, label in IMAGE_FIELDS.items():
        img = _field_image(sub, field, att_idx)
        if img['filename']:
            images.append({
                'field':        field,
                'label':        label,
                'filename':     img['filename'],
                'download_url': img['download_url'],
            })
    return images


def _get_ninea(sub):
    return str(_pick(
        sub,
        'ninea_classique', 'infos_marchand/ninea_classique',
        'ninea_allege',    'infos_marchand/ninea_allege',
        'ninea_rccm_classique_1', 'infos_marchand/ninea_rccm_classique_1',
    ) or '')


def _get_rccm(sub):
    return str(_pick(
        sub,
        'rccm_classique', 'infos_marchand/rccm_classique',
        'rccm_allege',    'infos_marchand/rccm_allege',
        'ninea_rccm_classique_2', 'infos_marchand/ninea_rccm_classique_2',
    ) or '')


def _unify_equipe(sub):
    """
    Unifie le libellé de l'équipe :
      1. nouveau format (calculate pull data)    : agent_equipe = "Mixx"
      2. ancien format à plat                    : equipes ∈ {"1","2"}
      3. ancien format préfixé (identification_agent/agent_equipe)
    """
    raw = _pick(sub, 'agent_equipe', 'identification_agent/agent_equipe')
    if raw:
        s = str(raw).strip()
        return EQUIPE_NORMALIZE.get(s, EQUIPE_NORMALIZE.get(s.lower(), s))
    code = _pick(sub, 'equipes', 'infos_marchand/equipes')
    if code:
        return EQUIPE_CODE_MAP.get(str(code).strip(), '')
    return ''


def _normalize_one(sub):
    att_idx = _build_att_index(sub)
    lat, lng = _decode_gps(sub)

    region_raw = str(_pick(sub, 'filtre_regions', 'contact_localisation/filtre_regions') or '').lower()
    dept_raw   = str(_pick(sub, 'fitre_departs',  'contact_localisation/fitre_departs')  or '')
    profil_raw = str(_pick(sub, 'profil_marchand', 'infos_marchand/profil_marchand') or '')
    type_raw   = str(_pick(sub, 'type_structure',  'infos_marchand/type_structure')  or '')
    pieces_raw = str(_pick(sub, 'pieces_dispos',   'infos_marchand/pieces_dispos')   or '')

    # Date = début de la collecte (heure Kobo), sur JJ/MM/AAAA côté template.
    start_raw = str(sub.get('start') or '')[:10]
    end_raw   = str(sub.get('end')   or '')[:10]
    submitted = str(sub.get('_submission_time') or '')[:10]
    date_iso  = start_raw or end_raw or submitted

    return {
        'num_marchand_pull': str(_pick(sub, 'numero_marchand', 'infos_marchand/numero_marchand') or '').strip(),
        'num_agent':         str(_pick(sub, 'numero_agent', 'identification_agent/numero_agent',
                                            'agent_numero', 'identification_agent/agent_numero') or ''),
        'agent_nom_prenom':  str(_pick(sub, 'agent_nom_prenom', 'identification_agent/agent_nom_prenom', 'nom_opener') or ''),
        'agent_id':          str(_pick(sub, 'agent_id_synthetique', 'identification_agent/agent_id_synthetique') or ''),
        'equipe':            _unify_equipe(sub),
        'team':              str(_pick(sub, 'agent_team', 'identification_agent/agent_team') or ''),
        'num_opener_old':    str(_pick(sub, 'numero_opener') or ''),

        'nom_structure_marchand':  str(_pick(sub, 'nom_structure', 'infos_marchand/nom_structure') or ''),
        'type_structure_marchand': TYPE_STRUCTURE_MAP.get(type_raw, type_raw),
        'profil_marchand':         PROFIL_MAP.get(profil_raw, profil_raw),
        'nom_prenom_cni':          str(_pick(sub, 'nom_prenom_cni', 'infos_marchand/nom_prenom_cni') or ''),
        'cni_passeport':           str(_pick(sub, 'numero_cni', 'infos_marchand/numero_cni') or ''),
        'pieces_dispos':           PIECES_MAP.get(pieces_raw, pieces_raw),
        'ninea':                   _get_ninea(sub),
        'rccm':                    _get_rccm(sub),

        'numero_gerant':  str(_pick(sub, 'numero_gerant', 'contact_localisation/numero_gerant') or ''),
        'email_gerant':   str(_pick(sub, 'email_gerant',  'contact_localisation/email_gerant')  or ''),
        'region':         REGION_MAP.get(region_raw, region_raw.title()),
        'departement':    dept_raw.replace('_', ' ').title(),
        'adresse':        str(_pick(sub, 'adresse', 'contact_localisation/adresse') or ''),
        'latitude':       lat if lat is not None else '',
        'longitude':      lng if lng is not None else '',

        # Images : noms de champs utilisés par les templates
        'contrat_url':             _field_image(sub, 'pieces_jointes_1', att_idx)['download_url'],
        'recto_cni_url':           _field_image(sub, 'pieces_jointes_2', att_idx)['download_url'],
        'verso_cni_url':           _field_image(sub, 'pieces_jointes_3', att_idx)['download_url'],
        'ninea_url':               _field_image(sub, 'pieces_jointes_4', att_idx)['download_url'],
        'rccm_url':                _field_image(sub, 'pieces_jointes_5', att_idx)['download_url'],
        'justif_adresse_url':      _field_image(sub, 'pieces_jointes_6', att_idx)['download_url'],
        'photo_etablissement_url': _field_image(sub, 'photo',            att_idx)['download_url'],

        # Méta
        'date_remontee_marchand': date_iso,
        '_submission_time':       sub.get('_submission_time') or '',
        '_id':                    str(sub.get('_id') or ''),
        'images':                 _extract_named_images(sub),
    }


# ── API publique cache ───────────────────────────────────────────

def is_cache_ready() -> bool:
    global _mem_rows
    if _mem_rows is not None:
        return True
    try:
        data = cache.get(_CACHE_ROWS)
        if data is not None:
            _mem_rows = data
            _fetch_event.set()
            return True
    except Exception:
        pass
    return False


def fetch_rows() -> list:
    global _mem_rows
    if _mem_rows is not None:
        return _mem_rows
    try:
        data = cache.get(_CACHE_ROWS)
        if data is not None:
            _mem_rows = data
            _fetch_event.set()
            return data
    except Exception:
        pass
    return []


def start_background_fetch():
    if is_cache_ready():
        return
    if not _fetch_lock.acquire(blocking=False):
        logger.info("Marchand : fetch déjà en cours.")
        return

    def _worker():
        try:
            _do_fetch()
        except Exception as e:
            logger.error("Marchand BG fetch : %s", e)
        finally:
            _fetch_lock.release()

    threading.Thread(target=_worker, daemon=True, name='marchand-fetch').start()
    logger.info("Marchand : thread fetch démarré.")


def _do_fetch(limit=15000):
    global _mem_rows, _mem_time, _last_error
    _last_error = None

    base = settings.KOBO_BASE_URL.rstrip('/')
    uid = settings.KOBO_MARCHAND_ASSET_UID
    if not settings.KOBO_API_TOKEN or not uid:
        _last_error = "Token ou UID KoboToolbox manquant dans .env"
        logger.error("Marchand : %s", _last_error)
        _fetch_event.set()
        return

    rows = []
    url = f"{base}/api/v2/assets/{uid}/data/?format=json&limit=500"
    page = 0

    while url:
        try:
            resp = requests.get(url, headers=HEADERS(), timeout=30)
            if resp.status_code in (401, 404):
                _last_error = (
                    f"Kobo a répondu HTTP {resp.status_code} "
                    f"(vérifier KOBO_API_TOKEN et KOBO_MARCHAND_ASSET_UID)"
                )
                logger.error("Marchand : %s", _last_error)
                _fetch_event.set()
                return
            resp.raise_for_status()
            data = resp.json()
            results = data.get('results', [])
            rows.extend(_normalize_one(s) for s in results)
            del results
            resp.close()
            url = data.get('next')
            page += 1
            if len(rows) >= limit:
                break
        except requests.exceptions.ConnectionError:
            _last_error = "Connexion à KoboToolbox impossible"
            logger.error("Marchand : %s", _last_error)
            _fetch_event.set()
            return
        except Exception as e:
            _last_error = f"Erreur page {page} : {e}"
            logger.error("Marchand : %s", _last_error)
            _fetch_event.set()
            return

    if not rows:
        _last_error = "Aucune donnée reçue de Kobo"
        logger.warning("Marchand : %s", _last_error)
        _fetch_event.set()
        return

    logger.info("Marchand : %d rows normalisées.", len(rows))
    now_str = datetime.now().strftime('%d/%m/%Y à %H:%M')

    _mem_rows = rows
    _mem_time = now_str
    _fetch_event.set()

    _try_store_cache(rows, now_str)


def _try_store_cache(rows, now_str):
    timeout = getattr(settings, 'KOBO_CACHE_TIMEOUT', 14400)
    for attempt in range(2):
        try:
            cache.set(_CACHE_ROWS, rows, timeout=timeout)
            cache.set(_CACHE_TIME, now_str, timeout=timeout + 86400)
            logger.info("Marchand : %d rows en cache DB.", len(rows))
            return
        except Exception as e:
            if attempt == 0:
                logger.warning("Marchand : cache DB raté (%s) — createcachetable…", e)
                try:
                    from django.core.management import call_command
                    call_command('createcachetable', verbosity=0)
                except Exception:
                    pass
            else:
                logger.warning("Marchand : cache DB indisponible, mémoire seule utilisée.")


# ── Aliases & utilitaires ────────────────────────────────────────

def fetch_submissions():
    return fetch_rows()


def normalize(submissions):
    if not submissions:
        return []
    if isinstance(submissions[0], dict) and 'num_marchand_pull' in submissions[0]:
        return submissions
    return [_normalize_one(s) for s in submissions]


def get_cache_timestamp():
    if _mem_time:
        return _mem_time
    try:
        return cache.get(_CACHE_TIME)
    except Exception:
        return None


def get_last_error() -> str | None:
    return _last_error


def is_fetch_running() -> bool:
    return _fetch_lock.locked()


def invalidate_cache():
    global _mem_rows, _mem_time
    _mem_rows = None
    _mem_time = None
    _fetch_event.clear()
    try:
        cache.delete(_CACHE_ROWS)
        cache.delete(_CACHE_TIME)
    except Exception:
        pass
    logger.info("Cache marchand invalidé.")


def deduplicate_first(rows: list) -> list:
    """Garde la première soumission par numéro marchand (ordre chronologique)."""
    seen: set = set()
    out: list = []
    for r in rows:
        num = (r.get('num_marchand_pull') or '').strip()
        if num:
            if num in seen:
                continue
            seen.add(num)
        out.append(r)
    return out
