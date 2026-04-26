"""
Génère pull_marchand.csv depuis le Formulaire 1 (DEMANDE CREATION MARCHAND)
et l'uploade dans les médias du Formulaire 2 sur KoBoToolbox.

Structure CSV confirmée (séparateur ;) :
num_marchand_pull;equipe;num_opener;nom_structure_marchand;type_structure_marchand;
profil_marchand;region;departement;adresse;latitude;longitude;cni_passeport;date_remontee_marchand
"""
import csv
import io
import logging
import os
import requests
from datetime import datetime
from django.conf import settings

logger = logging.getLogger('sync')

CSV_COLUMNS = [
    'num_marchand_pull', 'equipe', 'num_opener', 'nom_structure_marchand',
    'type_structure_marchand', 'profil_marchand', 'region', 'departement',
    'adresse', 'latitude', 'longitude', 'cni_passeport', 'date_remontee_marchand',
]

# ── Décodage des listes de choix Form 1 ──────────────────────
EQUIPE_MAP = {'1': 'Mixx', '2': 'Top Image'}
EQUIPE_NORMALIZE = {
    'mixx': 'Mixx', 'MIXX': 'Mixx', 'Mixx': 'Mixx',
    'top image': 'Top Image', 'TOP IMAGE': 'Top Image',
    'Top image': 'Top Image', 'Top Image': 'Top Image',
}
TYPE_STRUCTURE_MAP = {
    '1': 'SUPER MARCHE', '2': 'PHARMACIE',
    '3': 'RESTAURANT',   '4': 'COMMERCE',
}
PROFIL_MAP = {'1': 'ALLEGE', '2': 'CLASSIQUE'}
REGION_MAP = {
    'dakar': 'Dakar', 'ziguinchor': 'Ziguinchor', 'diourbel': 'Diourbel',
    'saint_louis': 'Saint-Louis', 'tambacounda': 'Tambacounda', 'kaolack': 'Kaolack',
    'thies': 'Thiès', 'louga': 'Louga', 'fatick': 'Fatick', 'kolda': 'Kolda',
    'matam': 'Matam', 'kaffrine': 'Kaffrine', 'kedougou': 'Kédougou', 'sedhiou': 'Sédhiou',
}


def _headers():
    return {
        'Authorization': f"Token {settings.KOBO_API_TOKEN}",
        'Accept': 'application/json',
    }


def _pick(sub, *keys):
    for k in keys:
        v = sub.get(k)
        if v not in (None, ''):
            return v
    return ''


def _resolve_equipe(sub):
    raw = _pick(sub, 'agent_equipe', 'identification_agent/agent_equipe')
    if raw:
        s = str(raw).strip()
        return EQUIPE_NORMALIZE.get(s, EQUIPE_NORMALIZE.get(s.lower(), s))
    code = _pick(sub, 'equipes', 'infos_marchand/equipes')
    if code:
        return EQUIPE_MAP.get(str(code).strip(), '')
    return ''


def _decode_gps(sub):
    """Extrait lat/lng depuis 'coordonnee_gps' (format : 'lat lng alt acc') ou '_geolocation'."""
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


def fetch_marchand_rows(limit=15000):
    """Récupère toutes les soumissions du formulaire Marchand avec pagination."""
    base = settings.KOBO_BASE_URL.rstrip('/')
    uid  = settings.KOBO_MARCHAND_ASSET_UID
    if not uid:
        logger.error("KOBO_MARCHAND_ASSET_UID non configuré.")
        return []

    results = []
    url = f"{base}/api/v2/assets/{uid}/data/?format=json&limit=1000"
    while url:
        try:
            resp = requests.get(url, headers=_headers(), timeout=30)
            resp.raise_for_status()
            data = resp.json()
            results.extend(data.get('results', []))
            url = data.get('next')
            if len(results) >= limit:
                break
        except Exception as e:
            logger.error("Erreur fetch Marchand : %s", e)
            break

    logger.info("Sync CSV : %d soumissions Marchand récupérées.", len(results))
    return results


def _deduplicate_submissions(submissions):
    """
    Garde la première soumission par numéro marchand.
    KoboToolbox retourne les résultats en ordre chronologique ascendant,
    donc la première occurrence est toujours la soumission originale.
    """
    seen = set()
    result = []
    for sub in submissions:
        num = str(_pick(sub, 'numero_marchand', 'infos_marchand/numero_marchand') or '').strip()
        if num:
            if num in seen:
                continue
            seen.add(num)
        result.append(sub)
    nb_dupes = len(submissions) - len(result)
    if nb_dupes:
        logger.info("CSV : %d doublon(s) supprimé(s) — %d marchands uniques.", nb_dupes, len(result))
    return result


def build_csv_content(submissions):
    """Construit le contenu CSV avec les vrais noms de champs et décodage des codes."""
    submissions = _deduplicate_submissions(submissions)

    buf = io.StringIO()
    writer = csv.writer(buf, delimiter=';', quoting=csv.QUOTE_MINIMAL)
    writer.writerow(CSV_COLUMNS)

    for sub in submissions:
        lat, lng = _decode_gps(sub)

        region_raw = str(_pick(sub, 'filtre_regions', 'contact_localisation/filtre_regions') or '').lower()
        region = REGION_MAP.get(region_raw, region_raw.title() if region_raw else '')

        dept_raw = str(_pick(sub, 'fitre_departs', 'contact_localisation/fitre_departs') or '')
        departement = dept_raw.replace('_', ' ').title() if dept_raw else ''

        type_raw   = str(_pick(sub, 'type_structure',  'infos_marchand/type_structure')  or '')
        profil_raw = str(_pick(sub, 'profil_marchand', 'infos_marchand/profil_marchand') or '')

        row = {
            'num_marchand_pull':       str(_pick(sub, 'numero_marchand', 'infos_marchand/numero_marchand') or ''),
            'equipe':                  _resolve_equipe(sub),
            'num_opener':              str(_pick(sub, 'numero_opener', 'agent_numero',
                                                 'identification_agent/agent_numero',
                                                 'numero_agent', 'identification_agent/numero_agent') or ''),
            'nom_structure_marchand':  str(_pick(sub, 'nom_structure', 'infos_marchand/nom_structure') or ''),
            'type_structure_marchand': TYPE_STRUCTURE_MAP.get(type_raw, type_raw),
            'profil_marchand':         PROFIL_MAP.get(profil_raw, profil_raw),
            'region':                  region,
            'departement':             departement,
            'adresse':                 str(_pick(sub, 'adresse', 'contact_localisation/adresse') or ''),
            'latitude':                str(lat) if lat is not None else '',
            'longitude':               str(lng) if lng is not None else '',
            'cni_passeport':           str(_pick(sub, 'numero_cni', 'infos_marchand/numero_cni') or ''),
            'date_remontee_marchand':  (sub.get('_submission_time', '') or '')[:10],
        }
        writer.writerow([row[col] for col in CSV_COLUMNS])

    return buf.getvalue()


def save_csv_locally(csv_content):
    """Sauvegarde le CSV dans media/pull_data/pull_marchand.csv."""
    path = settings.PULL_MARCHAND_CSV_PATH
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w', encoding='utf-8', newline='') as f:
        f.write(csv_content)
    logger.info("CSV sauvegardé localement : %s", path)


def upload_csv_to_kobo(csv_content, max_retries=3):
    """
    Uploade pull_marchand.csv dans les médias du Formulaire 2 sur KoBoToolbox.

    Ordre :
      1. Trouver et supprimer l'ancien fichier (KoboToolbox interdit les doublons)
      2. POST le nouveau fichier — jusqu'à max_retries tentatives si HTTP 5xx
    """
    import time

    base = settings.KOBO_BASE_URL.rstrip('/')
    uid  = settings.KOBO_OPENER_ASSET_UID
    if not uid:
        logger.warning("KOBO_OPENER_ASSET_UID non configuré — upload ignoré.")
        return False

    files_url = f"{base}/api/v2/assets/{uid}/files/"
    hdrs = _headers()

    # ── Étape 1 : supprimer l'ancien fichier ─────────────────────────────────────
    try:
        resp = requests.get(files_url, headers=hdrs, timeout=15)
        if resp.ok:
            for item in resp.json().get('results', []):
                if item.get('metadata', {}).get('filename') == 'pull_marchand.csv':
                    del_url = item.get('url', '')
                    if del_url:
                        dr = requests.delete(del_url, headers=hdrs, timeout=10)
                        if dr.ok:
                            logger.info("Ancien pull_marchand.csv supprimé.")
                        else:
                            logger.warning("Suppression : HTTP %s", dr.status_code)
                    break
    except Exception as e:
        logger.warning("Impossible de supprimer l'ancien fichier : %s", e)

    # ── Étape 2 : uploader avec retry sur erreurs 5xx ────────────────────────────
    csv_bytes = csv_content.encode('utf-8')   # sans BOM — KoboToolbox lit UTF-8 natif

    for attempt in range(1, max_retries + 1):
        try:
            files = {'content': ('pull_marchand.csv', csv_bytes, 'text/csv')}
            data  = {
                'file_type':   'form_media',
                'filename':    'pull_marchand.csv',
                'description': 'Données marchands pour pulldata() — généré automatiquement',
            }
            resp = requests.post(files_url, headers=hdrs,
                                 files=files, data=data, timeout=60)

            if resp.status_code in (200, 201):
                logger.info("pull_marchand.csv uploadé (tentative %d/%d).",
                            attempt, max_retries)
                return True

            # Erreur côté KoboToolbox — on réessaie si c'est un 5xx
            logger.warning("Upload tentative %d/%d : HTTP %s — %s",
                           attempt, max_retries, resp.status_code, resp.text[:200])
            if resp.status_code < 500 or attempt == max_retries:
                break  # erreur 4xx ou dernière tentative → inutile de réessayer

            wait = 2 ** attempt  # backoff exponentiel : 2s, 4s, 8s
            logger.info("Attente %ds avant réessai…", wait)
            time.sleep(wait)

        except Exception as e:
            logger.error("Erreur upload tentative %d/%d : %s", attempt, max_retries, e)
            if attempt == max_retries:
                break
            time.sleep(2 ** attempt)

    logger.error("Upload pull_marchand.csv échoué après %d tentatives.", max_retries)
    return False


def sync_pull_marchand_csv():
    """
    Point d'entrée principal (appelé par le scheduler et le webhook).
    1. Récupère les soumissions Marchand → 2. Génère CSV → 3. Sauvegarde local → 4. Upload Kobo
    """
    started = datetime.now()
    logger.info("=== Début sync pull_marchand.csv (%s) ===", started.strftime('%Y-%m-%d %H:%M:%S'))

    submissions = fetch_marchand_rows()
    nb = len(submissions)

    if nb == 0:
        logger.warning("Aucune soumission trouvée — CSV non mis à jour.")
        return {'status': 'warning', 'records': 0, 'message': 'Aucune soumission trouvée.', 'uploaded': False}

    csv_content  = build_csv_content(submissions)   # déduplique en interne
    nb_csv_lines = csv_content.count('\n') - 1       # lignes hors en-tête
    save_csv_locally(csv_content)
    uploaded = upload_csv_to_kobo(csv_content)

    elapsed = (datetime.now() - started).total_seconds()
    logger.info("=== Sync terminé : %d soumissions → %d marchands uniques, upload=%s, durée=%.1fs ===",
                nb, nb_csv_lines, uploaded, elapsed)

    return {
        'status':    'success',
        'records':   nb_csv_lines,
        'uploaded':  uploaded,
        'elapsed':   round(elapsed, 1),
        'timestamp': started.strftime('%Y-%m-%d %H:%M:%S'),
    }
