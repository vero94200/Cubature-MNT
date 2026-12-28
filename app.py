import csv
import io
import re
from urllib.parse import quote

import numpy as np
import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from src.import_formats import calques_dxf, surfaces_landxml
from src.cubature import (
    calculate_cubature_tin,
    calculate_cubature_grid,
    compute_difference_grid,
)

# ----------------------------------------------------------------------------
# Configuration
# ----------------------------------------------------------------------------
st.set_page_config(page_title="Cubature MNT", layout="wide", page_icon="🏗️")

REQUIRED = ["Est", "Nord", "Altitude"]
# Zones Conique Conforme (RGF93 / CC42 à CC50 = EPSG:3942 à 3950)
ZONES_CC = {f"CC{z} (EPSG:{3900 + z})": 3900 + z for z in range(42, 51)}
# Anciennes zones Lambert (datum NTF, remplacées par RGF93 / Lambert-93 en 2000)
ZONES_LAMBERT_NTF = {
    "Lambert I (NTF) (EPSG:27561)": 27561,
    "Lambert II (NTF) (EPSG:27562)": 27562,
    "Lambert II étendu (NTF) (EPSG:27572)": 27572,
    "Lambert III (NTF) (EPSG:27563)": 27563,
    "Lambert IV (NTF) (EPSG:27564)": 27564,
}
# Tous les systèmes proposés dans la zone de transformation (France métropolitaine)
SYSTEMES_FRANCE = {
    "Lambert-93 (RGF93) (EPSG:2154)": 2154,
    **ZONES_CC,
    **ZONES_LAMBERT_NTF,
    "UTM 30N (WGS84) (EPSG:32630)": 32630,
    "UTM 31N (WGS84) (EPSG:32631)": 32631,
    "UTM 32N (WGS84) (EPSG:32632)": 32632,
    "WGS84 lon/lat (degrés) (EPSG:4326)": 4326,
}
# Codes EPSG des anciennes zones NTF (transformation avec changement de datum)
EPSG_NTF = {27561, 27562, 27563, 27564, 27572}
# Ressources du service de calcul altimétrique de l'IGN (Géoplateforme), pour récupérer
# les altitudes d'un fichier KML/CSV sans altitude — https://data.geopf.fr/altimetrie/resources
RESSOURCES_ALTI = {
    "LiDAR HD – sans interpolation (défaut)": "ign_lidar_hd_mnt_multi_wld",
    "LiDAR HD – avec interpolation": "ign_lidar_hd_mnt_mono_wld",
    "RGE ALTI (MNT 1 m)": "ign_rge_alti_par_territoires",
}
MAPPING = {
    "est": "Est", "x": "Est", "easting": "Est", "e": "Est",
    "nord": "Nord", "y": "Nord", "northing": "Nord", "n": "Nord",
    "lon": "Est", "long": "Est", "lng": "Est", "longitude": "Est",
    "lat": "Nord", "latitude": "Nord",
    "altitude": "Altitude", "z": "Altitude", "elev": "Altitude",
    "elevation": "Altitude", "alt": "Altitude", "h": "Altitude",
}

st.markdown(
    """
    <style>
    div[data-testid="stMetric"] {
        background: rgba(128,128,128,0.08);
        border: 1px solid rgba(128,128,128,0.25);
        border-radius: 12px;
        padding: 10px 12px;
    }
    /* Métriques : texte réduit et retour à la ligne au lieu de la coupure "..." */
    div[data-testid="stMetricValue"],
    div[data-testid="stMetricValue"] > div {
        font-size: 1.1rem !important;
        white-space: normal !important;
        overflow: visible !important;
        text-overflow: clip !important;
        word-break: break-word;
    }
    div[data-testid="stMetricLabel"],
    div[data-testid="stMetricLabel"] *,
    div[data-testid="stMetricLabel"] p {
        white-space: normal !important;
        overflow: visible !important;
        text-overflow: clip !important;
        font-size: 0.78rem !important;
    }
    /* Bandeaux d'information (success vert, warning jaune, etc.) : plus compacts */
    div[data-testid="stAlert"] {
        padding-top: 0;
        padding-bottom: 0;
    }
    div[data-testid="stAlertContainer"] {
        padding-top: 6px;
        padding-bottom: 6px;
        min-height: 0;
    }
    div[data-testid="stAlertContainer"] p,
    div[data-testid="stAlertContainer"] li {
        font-size: 0.82rem !important;
        margin-bottom: 0;
    }
    div[data-testid="stAlertContainer"] svg {
        height: 0.95rem;
        width: 0.95rem;
        margin-top: 2px;
    }
    /* Zone d'import : textes et bouton plus petits, sur plusieurs lignes */
    section[data-testid="stFileUploaderDropzone"],
    div[data-testid="stFileUploaderDropzone"] {
        flex-wrap: wrap;
        gap: 8px;
        padding: 10px 12px;
    }
    div[data-testid="stFileUploaderDropzoneInstructions"] span,
    div[data-testid="stFileUploaderDropzoneInstructions"] small {
        font-size: 0.8rem !important;
        white-space: normal !important;
    }
    div[data-testid="stFileUploaderDropzone"] button {
        font-size: 0.8rem !important;
        white-space: normal !important;
        height: auto;
        padding: 4px 10px;
    }
    </style>
    """,
    unsafe_allow_html=True,
)


# ----------------------------------------------------------------------------
# Lecture et nettoyage des fichiers
# ----------------------------------------------------------------------------
def _est_nombre(cellule: str) -> bool:
    try:
        float(cellule.strip().strip('"\'').replace(",", "."))
        return True
    except ValueError:
        return False


def _nom_colonne(nom) -> str:
    """Normalise un nom de colonne : minuscules, sans guillemets, sans unité « (m) » / « [m] »."""
    nom = re.sub(r"[\(\[].*?[\)\]]", "", str(nom))
    return nom.strip().strip('"\'').strip().lower()


def lire_cao(file, cle: str) -> tuple[pd.DataFrame, dict]:
    """DXF ou LandXML : choix des calques / de la surface, coordonnées en mètres."""
    nom = file.name.lower()
    if nom.endswith(".dxf"):
        groupes = calques_dxf(file.getvalue())
        choix = st.multiselect("Calques à utiliser", list(groupes), default=list(groupes),
                               key=f"calques_{cle}_{file.name}")
        pts = [p for c in choix for p in groupes[c]]
        if st.checkbox("Ignorer les points à Z = 0", value=True, key=f"z0_{cle}"):
            pts = [p for p in pts if p[2] != 0]
    else:
        groupes = surfaces_landxml(file.getvalue())
        pts = groupes[st.selectbox("Surface", list(groupes), key=f"surf_{cle}_{file.name}")]
    df = pd.DataFrame(pts, columns=REQUIRED)
    return _finaliser(df, {"separateur": "—", "decimale": ".", "entete": False,
                           "avertissement": None, "kml": False, "projete": True,
                           "entete_reconnu": True,
                           "alt_nulle": bool((df["Altitude"] == 0).all())})


def lire_points(file) -> tuple[pd.DataFrame, dict]:
    """Lit un fichier de points CSV/TXT (séparateur, décimale et en-tête détectés automatiquement) ou KML.

    L'en-tête est facultatif. S'il est présent, les colonnes sont reconnues par leur nom
    (Est/X/lon, Nord/Y/lat, Altitude/Z/alt...) ; si les noms ne sont pas reconnus, les 3
    dernières colonnes sont utilisées (Est, Nord, Altitude).

    Retourne le DataFrame nettoyé (Est, Nord, Altitude) et un dict d'infos
    sur le nettoyage (lignes invalides, doublons...).
    """
    if file.name.lower().endswith(".kml"):
        return lire_kml(file)

    raw = file.getvalue().decode("utf-8-sig", errors="replace")
    lignes = [l for l in raw.splitlines() if l.strip()]
    if lignes and lignes[0].lstrip().startswith("#"):
        lignes[0] = lignes[0].lstrip().lstrip("#").strip()  # en-tête commenté : « #Est;Nord;Altitude »
    lignes = [lignes[0]] + [l for l in lignes[1:] if not l.lstrip().startswith("#")] if lignes else lignes
    if len(lignes) < 2:
        raise ValueError("Le fichier est vide ou ne contient qu'une ligne.")
    raw = "\n".join(lignes)

    echantillon = "\n".join(lignes[:20])
    sep = None
    for cand in (";", "\t"):  # séparateur présent le même nombre de fois sur chaque ligne
        nb = {l.count(cand) for l in lignes[:20]}
        if len(nb) == 1 and min(nb) >= 2:
            sep = cand
            break
    if sep is None:
        try:
            sep = csv.Sniffer().sniff(echantillon, delimiters=";,\t ").delimiter
        except csv.Error:
            sep = ";" if echantillon.count(";") > echantillon.count(",") else ","

    # Virgule décimale (ex. "12,5;45,2;101,3")
    decimal = "," if sep != "," and re.search(r"\d,\d", echantillon) else "."

    sep_regex = r"\s+" if sep == " " else sep

    # En-tête présent ? Oui si l'une des 3 dernières cellules de la 1re ligne n'est pas un nombre
    cellules = re.split(sep_regex, lignes[0].strip()) if sep == " " else lignes[0].split(sep)
    avec_entete = any(not _est_nombre(c) for c in cellules[-3:])

    infos_entete = None
    sans_alt = False  # fichier Est/Nord seul : altitudes à récupérer (IGN) ou à saisir
    if not avec_entete:
        df = pd.read_csv(io.StringIO(raw), sep=sep_regex, decimal=decimal,
                         header=None, engine="python")
        if df.shape[1] < 2:
            raise ValueError("Au moins 2 colonnes sont nécessaires (Est, Nord), 3 avec l'altitude.")
        if df.shape[1] == 2:
            df.columns = ["Est", "Nord"]
            df["Altitude"] = 0.0
            sans_alt = True
        else:
            df = df.iloc[:, -3:]
            df.columns = REQUIRED
    else:
        df = pd.read_csv(io.StringIO(raw), sep=sep_regex, decimal=decimal, engine="python")
        noms = list(df.columns)
        df.columns = [_nom_colonne(c) for c in df.columns]
        df = df.rename(columns=MAPPING)
        if ("Est" in df.columns and "Nord" in df.columns and "Altitude" not in df.columns
                and not df.columns.duplicated().any()):
            df = df[["Est", "Nord"]].assign(Altitude=0.0)  # en-tête Est/Nord sans altitude
            sans_alt = True
        elif any(c not in df.columns for c in REQUIRED) or df.columns.duplicated().any():
            # Noms non reconnus : on retombe sur les 3 dernières colonnes (ou 2 : Est, Nord)
            if len(noms) < 2:
                raise ValueError(
                    f"Au moins 2 colonnes sont nécessaires (Est, Nord), 3 avec l'altitude. Colonnes trouvées : {noms}"
                )
            df = pd.read_csv(io.StringIO(raw), sep=sep_regex, decimal=decimal, engine="python")
            if len(noms) == 2:
                df.columns = ["Est", "Nord"]
                df["Altitude"] = 0.0
                sans_alt = True
                infos_entete = (f"En-tête non reconnu ({', '.join(map(str, noms))}) : "
                                "colonnes lues dans l'ordre Est, Nord ; altitudes absentes.")
            else:
                df = df.iloc[:, -3:]
                infos_entete = f"En-tête non reconnu ({', '.join(map(str, noms[-3:]))}) : colonnes lues dans l'ordre Est, Nord, Altitude."
                df.columns = REQUIRED

    return _finaliser(df, {"separateur": repr(sep), "decimale": decimal, "entete": avec_entete,
                           "avertissement": infos_entete, "kml": False, "alt_nulle": sans_alt,
                           "entete_reconnu": avec_entete and infos_entete is None})


def _finaliser(df: pd.DataFrame, extra: dict) -> tuple[pd.DataFrame, dict]:
    """Nettoyage commun (valeurs invalides, doublons XY) + dict d'infos."""
    df = df[REQUIRED].apply(pd.to_numeric, errors="coerce")
    n_brut = len(df)
    df = df.dropna()
    n_invalides = n_brut - len(df)

    # Doublons XY : on moyenne les altitudes (évite les erreurs de triangulation)
    n_avant = len(df)
    df = df.groupby(["Est", "Nord"], as_index=False)["Altitude"].mean()
    n_doublons = n_avant - len(df)

    if len(df) < 3:
        raise ValueError("Moins de 3 points valides : impossible de calculer un MNT.")

    infos = {"lignes": n_brut, "invalides": n_invalides, "doublons": n_doublons, **extra}
    return df, infos


def lire_kml(file) -> tuple[pd.DataFrame, dict]:
    """Lit un fichier KML : tous les points, sommets de lignes et de polygones.

    Le KML est toujours en WGS84 (longitude, latitude, altitude). Sans altitude, elle vaut 0.
    """
    import xml.etree.ElementTree as ET

    try:
        racine = ET.fromstring(file.getvalue())
    except ET.ParseError as e:
        raise ValueError(f"Fichier KML invalide : {e}")

    pts = []
    for el in racine.iter():
        balise = el.tag.split("}")[-1]
        if not el.text:
            continue
        if balise == "coordinates":        # "lon,lat[,alt] lon,lat[,alt] ..."
            triplets = [t.split(",") for t in el.text.split()]
        elif balise == "coord":            # gx:coord : "lon lat [alt]"
            triplets = [el.text.split()]
        else:
            continue
        for v in triplets:
            if len(v) >= 2:
                try:
                    pts.append((float(v[0]), float(v[1]), float(v[2]) if len(v) >= 3 else 0.0))
                except ValueError:
                    pass

    if not pts:
        raise ValueError("Aucune coordonnée trouvée dans le fichier KML.")
    df = pd.DataFrame(pts, columns=REQUIRED)
    return _finaliser(df, {"separateur": "—", "decimale": ".", "entete": False,
                           "avertissement": None, "kml": True,
                           "alt_nulle": bool((df["Altitude"] == 0).all())})


def semble_wgs84(df: pd.DataFrame) -> bool:
    """Heuristique : valeurs dans les bornes lon/lat ET emprise de quelques degrés au plus."""
    est, nord = df["Est"], df["Nord"]
    return bool(
        est.between(-180, 180).all() and nord.between(-90, 90).all()
        and (est.max() - est.min()) < 5 and (nord.max() - nord.min()) < 5
    )


def epsg_utm(lon: float, lat: float) -> int:
    """Code EPSG du fuseau UTM (WGS84) contenant le point."""
    zone = int((lon + 180) // 6) + 1
    return (32600 if lat >= 0 else 32700) + zone


def transformer_points(df: pd.DataFrame, epsg_source: int, epsg_cible: int) -> pd.DataFrame:
    """Transforme les colonnes Est/Nord d'un système vers un autre (l'altitude n'est pas modifiée)."""
    from pyproj import Transformer

    tr = Transformer.from_crs(epsg_source, epsg_cible, always_xy=True)
    x, y = tr.transform(df["Est"].to_numpy(), df["Nord"].to_numpy())
    out = df.copy()
    out["Est"], out["Nord"] = x, y
    return out


def wgs84_vers_metres(df: pd.DataFrame, epsg_cible: int) -> pd.DataFrame:
    """Convertit Est=longitude / Nord=latitude (EPSG:4326) vers un CRS projeté en mètres."""
    return transformer_points(df, 4326, epsg_cible)


def altitudes_ign(lons, lats, resource: str, taille_paquet: int = 100) -> np.ndarray:
    """Interroge le service de calcul altimétrique de l'IGN (data.geopf.fr) par paquets.

    Est=longitude, Nord=latitude (WGS84). Renvoie un tableau d'altitudes (NaN si le point
    est hors couverture, le service renvoyant -99999). Limite d'usage : 5 requêtes/s par IP.
    """
    import json
    import time
    import urllib.parse
    import urllib.request

    alt = np.full(len(lons), np.nan)
    url = "https://data.geopf.fr/altimetrie/1.0/calcul/alti/rest/elevation.json"
    for i in range(0, len(lons), taille_paquet):
        lo = [f"{v:.6f}" for v in lons[i:i + taille_paquet]]
        la = [f"{v:.6f}" for v in lats[i:i + taille_paquet]]
        qs = urllib.parse.urlencode({
            "lon": "|".join(lo), "lat": "|".join(la), "resource": resource,
            "delimiter": "|", "indent": "false", "measures": "false", "zonly": "false",
        })
        req = urllib.request.Request(f"{url}?{qs}", headers={"User-Agent": "cubature-mnt/1.0"})
        with urllib.request.urlopen(req, timeout=30) as rep:
            data = json.loads(rep.read().decode("utf-8"))
        for j, e in enumerate(data.get("elevations", [])[:len(lo)]):
            z = e.get("z")
            if z is not None and float(z) > -90000:
                alt[i + j] = float(z)
        if i + taille_paquet < len(lons):
            time.sleep(0.25)  # respect de la limite de 5 requêtes/s
    return alt


def proposer_altitudes_ign(df0: pd.DataFrame, infos0: dict, cle: str, fichier,
                           wgs84: bool = True, epsg_src=None,
                           remplace: bool = False) -> tuple[pd.DataFrame, dict]:
    """Propose la récupération des altitudes depuis le service altimétrique IGN (tous formats).

    wgs84 : True si Est/Nord sont lon/lat (KML, fichier WGS84) ; sinon coordonnées projetées en
    mètres, dont le code EPSG (epsg_src) est nécessaire pour les convertir en lon/lat avant l'appel.
    remplace : True si le fichier a déjà des altitudes (elles seront remplacées par celles de l'IGN).

    Le résultat est mémorisé dans st.session_state (par fichier, projection et source choisie) pour
    ne pas être perdu au rechargement de la page. Retourne (df, infos) mis à jour.
    """
    cle_alt = f"altign_{cle}_{fichier.name}_{fichier.size}_{'wgs84' if wgs84 else epsg_src}"
    if remplace:
        st.info("Les altitudes du fichier seront remplacées par celles de l'IGN.")
    else:
        st.warning("⚠️ Aucune altitude (ou toutes à 0) dans ce fichier.")
    if not wgs84 and not epsg_src:
        st.warning("Pour interroger l'IGN, indiquez la projection de vos fichiers dans la barre latérale "
                   "(« Projection métrique » : Lambert-93, CC47, UTM… ou code EPSG).")
        return df0, infos0
    if len(df0) > 2000:
        st.caption(f"{len(df0):,} points : interrogation de l'IGN par paquets de 100 "
                   f"(max 5 requêtes/s), comptez environ {len(df0) / 400:.0f} s.".replace(",", " "))
    src_alt = st.radio(
        "Source altimétrique IGN", list(RESSOURCES_ALTI), key=f"altsrc_{cle}",
        help="LiDAR HD : relevés laser IGN (couverture complète en Vendée), précision décimétrique. "
             "« Sans interpolation » : altitude de la mesure LiDAR la plus proche (brute). "
             "« Avec interpolation » : valeur interpolée entre les mesures voisines. "
             "RGE ALTI : MNT 1 m de référence IGN. Altitudes en mètres, arrondies au cm.",
    )
    if st.button("🌐 Récupérer les altitudes depuis l'IGN", key=f"altrbt_{cle}", type="primary"):
        try:
            if wgs84:
                lons, lats = df0["Est"].to_numpy(), df0["Nord"].to_numpy()
            else:  # coordonnées projetées -> lon/lat WGS84 pour interroger l'IGN
                from pyproj import Transformer

                tr = Transformer.from_crs(int(epsg_src), 4326, always_xy=True)
                lons, lats = tr.transform(df0["Est"].to_numpy(), df0["Nord"].to_numpy())
                lons, lats = np.asarray(lons), np.asarray(lats)
            if not (np.isfinite(lons).all() and np.isfinite(lats).all()):
                st.error("Conversion en lon/lat impossible : la projection choisie ne correspond pas "
                         "aux coordonnées du fichier.")
                return df0, infos0
            if not en_france((float(np.mean(lats)), float(np.mean(lons)))):
                st.warning("⚠️ Avec cette projection, les points ne tombent pas en France : "
                           "vérifiez le système de coordonnées (l'IGN ne couvre que la France).")
            with st.spinner("Interrogation du service altimétrique de l'IGN..."):
                z = altitudes_ign(lons, lats, RESSOURCES_ALTI[src_alt])
            n_ok = int(np.isfinite(z).sum())
            if n_ok == 0:
                st.error("Aucune altitude récupérée : zone hors couverture IGN ou service indisponible.")
                return df0, infos0
            df0 = df0.assign(Altitude=np.where(np.isfinite(z), z, 0.0))
            st.session_state[cle_alt] = (src_alt, df0[REQUIRED].copy())
            if n_ok < len(df0):
                st.caption(f"⚠️ {len(df0) - n_ok} point(s) hors couverture IGN (altitude laissée à 0).")
            return df0, {**infos0, "alt_nulle": False}
        except Exception as e:
            st.error(f"❌ Récupération IGN impossible : {e}")
            return df0, infos0
    if cle_alt in st.session_state and st.session_state[cle_alt][0] == src_alt:
        return st.session_state[cle_alt][1].copy(), {**infos0, "alt_nulle": False}
    return df0, infos0


def centre_wgs84(df: pd.DataFrame, epsg_source):
    """Centre (lat, lon) WGS84 de l'emprise des points ; epsg_source = 4326 si déjà en lon/lat.
    Retourne None si le système source est inconnu ou si le résultat est incohérent."""
    if epsg_source is None or df is None or len(df) == 0:
        return None
    try:
        from pyproj import Transformer

        est = (float(df["Est"].min()) + float(df["Est"].max())) / 2
        nord = (float(df["Nord"].min()) + float(df["Nord"].max())) / 2
        lon, lat = Transformer.from_crs(epsg_source, 4326, always_xy=True).transform(est, nord)
    except Exception:
        return None
    if not (np.isfinite(lat) and np.isfinite(lon) and -90 <= lat <= 90 and -180 <= lon <= 180):
        return None
    return float(lat), float(lon)


def liens_carte(lat: float, lon: float, libelle: str) -> str:
    """Liens Markdown (Google Maps, Plans d'Apple, Google Earth) vers un point WGS84."""
    ll = f"{lat:.6f},{lon:.6f}"
    gmaps = f"https://www.google.com/maps/search/?api=1&query={ll}"
    apple = f"https://maps.apple.com/?ll={ll}&q={quote(libelle)}&z=17"
    earth = f"https://earth.google.com/web/search/{ll}"
    return f"[Google Maps]({gmaps}) · [Plans]({apple}) · [Google Earth]({earth})"


def en_france(centre) -> bool:
    """Position plausible en France métropolitaine (zone large, Corse comprise)."""
    return bool(centre) and 41 <= centre[0] <= 52 and -6 <= centre[1] <= 10


def candidats_position(df: pd.DataFrame, wgs84_probable: bool, epsg_choisi) -> list:
    """Interprétations plausibles de la position d'un fichier, indépendamment du choix des coordonnées.

    Retourne une liste de (libellé du système supposé, (lat, lon)). Pour des coordonnées en mètres,
    on essaie Lambert-93 et les zones CC42 à CC50 et on ne garde que les positions en France ;
    la projection actuellement choisie est toujours proposée en premier si elle donne un point valide."""
    cands = []
    if wgs84_probable:
        c = centre_wgs84(df, 4326)
        if c:
            cands.append(("WGS84 lon, lat", c))
        inv = centre_wgs84(df.rename(columns={"Est": "Nord", "Nord": "Est"}), 4326)
        if en_france(inv) and not en_france(c):
            cands.insert(0, ("WGS84 lat, lon (colonnes inversées)", inv))
        return cands
    essais = ([("Lambert-93", 2154)] + [(n.split(" ")[0], e) for n, e in ZONES_CC.items()]
              + [("UTM 30N", 32630), ("UTM 31N", 32631), ("UTM 32N", 32632)])
    if epsg_choisi and epsg_choisi not in [e for _, e in essais]:
        essais.append((f"EPSG:{epsg_choisi}", epsg_choisi))
    for lib, e in essais:
        c = centre_wgs84(df, e)
        if c and (en_france(c) or e == epsg_choisi):
            cands.append((lib + (" · choix actuel" if e == epsg_choisi else ""), c))
    cands.sort(key=lambda t: "choix actuel" not in t[0])
    return cands


def afficher_liens(libelle: str, centre, detail: str = "") -> None:
    """Affichage compact : libellé + coordonnées copiables + liens, sur 2 lignes."""
    if centre is None:
        st.markdown(f"**{libelle}** : position non calculable — vérifiez le système de coordonnées.")
    else:
        lat, lon = centre
        st.markdown(f"**{libelle}**" + (f" — {detail}" if detail else "")
                    + f" · `{lat:.6f}, {lon:.6f}`")  # code en ligne : copiable, plus compact
        st.markdown(liens_carte(lat, lon, libelle))


def emprise(df: pd.DataFrame) -> tuple[float, float, float, float]:
    return df["Est"].min(), df["Nord"].min(), df["Est"].max(), df["Nord"].max()


def recouvrement(a: pd.DataFrame, b: pd.DataFrame) -> float:
    """Part (0-1) de l'emprise du projet couverte par l'emprise du TN."""
    ax0, ay0, ax1, ay1 = emprise(a)
    bx0, by0, bx1, by1 = emprise(b)
    w = max(0.0, min(ax1, bx1) - max(ax0, bx0))
    h = max(0.0, min(ay1, by1) - max(ay0, by0))
    aire_b = (bx1 - bx0) * (by1 - by0)
    return (w * h) / aire_b if aire_b > 0 else 0.0


@st.cache_data(show_spinner=False)
def calculer(df_tn, df_proj, methode, resolution):
    if methode == "tin":
        return calculate_cubature_tin(df_tn, df_proj)
    return calculate_cubature_grid(df_tn, df_proj, resolution)


@st.cache_data(show_spinner=False)
def calculer_ecarts(df_tn, df_proj, resolution):
    return compute_difference_grid(df_tn, df_proj, resolution)


def resolution_carte(df_tn, df_proj, methode, resolution):
    """Pas de la grille de la carte : celui de la grille, sinon ~400 cellules sur le grand côté."""
    if methode == "grille":
        return resolution
    w = min(df_tn["Est"].max(), df_proj["Est"].max()) - max(df_tn["Est"].min(), df_proj["Est"].min())
    h = min(df_tn["Nord"].max(), df_proj["Nord"].max()) - max(df_tn["Nord"].min(), df_proj["Nord"].min())
    return max(max(w, h, 1.0) / 400, 0.05)


JAUNE = np.array([255, 221, 0], dtype=float)   # déblais
ROUGE = np.array([220, 30, 30], dtype=float)   # remblais
NEUTRE = np.array([130, 130, 130], dtype=float)
FOND = np.array([30, 34, 40], dtype=np.uint8)  # hors données


def chainer_aretes(aretes):
    """Assemble des segments (paires de clés de nœuds) en lignes continues.

    Renvoie une liste de (liste de clés, fermée) : une ligne est fermée quand elle revient à son point de départ.
    """
    voisins = {}
    for a, b in aretes:
        voisins.setdefault(a, []).append(b)
        voisins.setdefault(b, []).append(a)
    utilisees = set()

    def suivre(debut, vers):
        chaine, courant, suivant = [debut], debut, vers
        while True:
            e = frozenset((courant, suivant))
            if e in utilisees:
                break
            utilisees.add(e)
            chaine.append(suivant)
            libres = [n for n in voisins[suivant] if frozenset((suivant, n)) not in utilisees]
            if not libres:
                break
            courant, suivant = suivant, libres[0]
        return chaine

    lignes = []
    for noeud in [n for n, v in voisins.items() if len(v) == 1]:  # lignes ouvertes : depuis une extrémité
        for v in voisins[noeud]:
            if frozenset((noeud, v)) not in utilisees:
                lignes.append(suivre(noeud, v))
    for a, b in aretes:  # il ne reste que des boucles fermées
        if frozenset((a, b)) not in utilisees:
            lignes.append(suivre(a, b))
    return [(c, len(c) > 3 and c[0] == c[-1]) for c in lignes]


def lignes_de_niveau(xi, yi, z, niveau: float = 0.0):
    """Lignes où la grille z (ny × nx) vaut `niveau` (algorithme « marching squares »).

    xi (nx,) et yi (ny,) sont les coordonnées de la grille ; les cellules contenant des NaN sont ignorées.
    Renvoie une liste de (tableau N×2 de points Est/Nord, fermée).
    """
    xi, yi, z = np.asarray(xi, float), np.asarray(yi, float), np.asarray(z, float)
    haut = np.where(np.isnan(z), False, z > niveau)
    ok = ~np.isnan(z)
    a, b, c, d = haut[:-1, :-1], haut[:-1, 1:], haut[1:, 1:], haut[1:, :-1]
    nb = a.astype(int) + b + c + d
    valide = ok[:-1, :-1] & ok[:-1, 1:] & ok[1:, 1:] & ok[1:, :-1]
    cellules = np.argwhere(valide & (nb > 0) & (nb < 4))

    def point(cle):  # position du passage par `niveau` sur une arête de la grille
        genre, r, k = cle
        if genre == "h":  # arête horizontale (r, k) -> (r, k+1)
            z0, z1 = z[r, k], z[r, k + 1]
            t = (niveau - z0) / (z1 - z0)
            return xi[k] + t * (xi[k + 1] - xi[k]), yi[r]
        z0, z1 = z[r, k], z[r + 1, k]  # arête verticale (r, k) -> (r+1, k)
        t = (niveau - z0) / (z1 - z0)
        return xi[k], yi[r] + t * (yi[r + 1] - yi[r])

    aretes = []
    for r, k in cellules:
        r, k = int(r), int(k)
        ha, hb, hc, hd = bool(a[r, k]), bool(b[r, k]), bool(c[r, k]), bool(d[r, k])
        bas, droite, haut_, gauche = ("h", r, k), ("v", r, k + 1), ("h", r + 1, k), ("v", r, k)
        coupees = [e for e, cond in ((bas, ha != hb), (droite, hb != hc),
                                     (haut_, hd != hc), (gauche, ha != hd)) if cond]
        if len(coupees) == 2:
            aretes.append((coupees[0], coupees[1]))
        elif len(coupees) == 4:  # cas du col : on départage avec la valeur au centre de la cellule
            centre_haut = float(np.mean([z[r, k], z[r, k + 1], z[r + 1, k + 1], z[r + 1, k]])) > niveau
            if centre_haut == ha:
                aretes += [(bas, droite), (haut_, gauche)]
            else:
                aretes += [(gauche, bas), (droite, haut_)]
    cache = {}
    sortie = []
    for chaine, fermee in chainer_aretes(aretes):
        for cle in chaine:
            if cle not in cache:
                cache[cle] = point(cle)
        sortie.append((np.array([cache[cle] for cle in chaine]), fermee))
    return sortie


def zones_ecart(xi, yi, diff, niveau: float, signe: int):
    """Contours fermés des zones où signe × diff > niveau (signe = +1 : déblais, −1 : remblais).

    Les bords de l'emprise (cellules sans donnée) sont placés à mi-cellule ; les îlots et trous sont des
    contours fermés distincts. Renvoie [(tableau N×2, True)].
    """
    from scipy.ndimage import convolve

    xi, yi = np.asarray(xi, float), np.asarray(yi, float)
    f = signe * np.asarray(diff, float) - niveau
    if not (np.isfinite(f) & (f > 0)).any() or len(xi) < 2 or len(yi) < 2:
        return []
    # Anneau vide autour de la grille : les contours se referment sur le bord de l'emprise
    f = np.pad(f, 1, constant_values=np.nan)
    xp = np.concatenate([[xi[0] - (xi[1] - xi[0])], xi, [xi[-1] + (xi[-1] - xi[-2])]])
    yp = np.concatenate([[yi[0] - (yi[1] - yi[0])], yi, [yi[-1] + (yi[-1] - yi[-2])]])
    valide = np.isfinite(f)
    noyau = np.ones((3, 3))
    somme = convolve(np.where(valide, np.abs(f), 0.0), noyau, mode="constant")
    nb = convolve(valide.astype(float), noyau, mode="constant")
    # Nœud sans donnée : valeur négative de même ordre que ses voisins -> bord au milieu de l'arête
    moy = np.where(nb > 0, somme / np.maximum(nb, 1.0), 1.0)
    g = np.where(valide, f, -np.maximum(moy, 1e-9))
    return [(c, True) for c, _ in lignes_de_niveau(xp, yp, g, 0.0)]


def contour_polylignes(df: pd.DataFrame, mode: str = "convexe", facteur: float = 3.0):
    """Contour des points sous forme de polylignes (pour l'export CAO) : [(tableau N×2, fermée)]."""
    res = contour_points(df, mode, facteur)
    if res is None:
        return []
    xs, ys, _ = res
    if mode == "convexe":
        return [(np.column_stack([xs[:-1], ys[:-1]]), True)]
    aretes = [((xs[i], ys[i]), (xs[i + 1], ys[i + 1])) for i in range(0, len(xs), 3)]
    return [(np.array(chaine), fermee) for chaine, fermee in chainer_aretes(aretes)]


def altitudes_sur_points(df: pd.DataFrame, xy) -> np.ndarray:
    """Altitude en chaque (Est, Nord) de xy : valeur exacte si c'est un point de df, sinon interpolation
    sur le maillage triangulé (TIN), à défaut le point le plus proche."""
    from scipy.interpolate import LinearNDInterpolator, NearestNDInterpolator

    pts = df[["Est", "Nord"]].to_numpy(dtype=float)
    z = df["Altitude"].to_numpy(dtype=float)
    xy = np.asarray(xy, dtype=float).reshape(-1, 2)
    exact = {(float(x), float(y)): float(v) for (x, y), v in zip(pts, z)}
    out = np.array([exact.get((float(x), float(y)), np.nan) for x, y in xy])
    manque = np.isnan(out)
    if manque.any():
        zi = LinearNDInterpolator(pts, z)(xy[manque])
        vide = np.isnan(zi)
        if vide.any():
            zi[vide] = NearestNDInterpolator(pts, z)(xy[manque][vide])
        out[manque] = zi
    return out


def polylignes_3d(polylignes, df: pd.DataFrame):
    """Ajoute l'altitude (prise sur le nuage de points df) à chaque sommet : [(N×2, fermée)] -> [(N×3, fermée)]."""
    sortie = []
    for coords, fermee in polylignes:
        coords = np.asarray(coords, dtype=float)
        sortie.append((np.column_stack([coords, altitudes_sur_points(df, coords)]), fermee))
    return sortie


def construire_scr(couches: list) -> str:
    """Script ZWCAD/AutoCAD (.scr) qui dessine des calques de polylignes et de points 3D.

    couches : liste de dicts {nom, couleur (n° AutoCAD), polylignes: [(tableau N×2 ou N×3, fermée)],
    points: tableau N×3 ou None}. Un tableau N×3 donne une polyligne 3D (_3DPOLY), N×2 une polyligne
    plane (_PLINE). Les accrochages sont suspendus pendant le tracé puis rétablis.
    """
    def xy(p):
        return f"{p[0]:.3f},{p[1]:.3f}"

    L = ['(setq cub_cl (getvar "CLAYER") cub_os (getvar "OSMODE"))',
         '(setvar "OSMODE" 0)']
    for c in couches:
        L += ["_-LAYER", "_M", c["nom"], "_C", str(c["couleur"]), c["nom"], ""]
        for coords, fermee in c.get("polylignes", []):
            coords = np.asarray(coords, dtype=float)
            if len(coords) < 2:
                continue
            if fermee and np.allclose(coords[0], coords[-1]):
                coords = coords[:-1]  # le dernier point répète le premier : _C referme la polyligne
            if fermee and len(coords) < 3:
                fermee = False
            if coords.shape[1] == 3:
                L.append("_3DPOLY")
                L += [f"{p[0]:.3f},{p[1]:.3f},{p[2]:.3f}" for p in coords]
            else:
                L.append("_PLINE")
                L += [xy(p) for p in coords]
            L.append("_C" if fermee else "")
        pts = c.get("points")
        if pts is not None:
            for p in pts:
                L += ["_POINT", f"{p[0]:.3f},{p[1]:.3f},{p[2]:.3f}"]
    L += ['(setvar "OSMODE" cub_os)', '(setvar "CLAYER" cub_cl)', "_ZOOM", "_E"]
    return "\r\n".join(L) + "\r\n"


def figure_carte(xi, yi, diff: np.ndarray, seuil: float) -> go.Figure:
    """Carte interactive (zoom, déplacement, survol) : jaune = déblais, rouge = remblais, gris = négligeable.

    La couleur est plus vive quand l'épaisseur à déblayer/remblayer est grande.
    """
    # Sous-échantillonnage si trop dense (fluidité de l'affichage)
    pas = int(np.ceil(max(diff.shape) / 800))
    if pas > 1:
        diff, xi, yi = diff[::pas, ::pas], xi[::pas], yi[::pas]

    valid = ~np.isnan(diff)
    vmax = float(np.percentile(np.abs(diff[valid]), 95)) if valid.any() else 1.0
    vmax = max(vmax, 1e-6, seuil * 1.001)

    t = min(seuil / (2 * vmax), 0.499)
    a, b = 0.5 - t, 0.5 + t

    def rgb(c, k=1.0):
        return "rgb({},{},{})".format(*(int(v * k) for v in c))

    colorscale = [
        [0.0, rgb(ROUGE)], [a, rgb(ROUGE, 0.55)],
        [a, rgb(NEUTRE)], [b, rgb(NEUTRE)],
        [b, rgb(JAUNE, 0.55)], [1.0, rgb(JAUNE)],
    ]

    fig = go.Figure(
        go.Heatmap(
            x=xi, y=yi, z=diff,
            zmin=-vmax, zmax=vmax, colorscale=colorscale,
            hoverongaps=False,
            hovertemplate="Est : %{x:.1f} m<br>Nord : %{y:.1f} m<br>Écart : %{z:+.2f} m<extra></extra>",
            colorbar=dict(title="Écart (m)", thickness=14),
        )
    )
    fig.update_layout(
        height=600,
        margin=dict(l=0, r=0, t=10, b=0),
        plot_bgcolor=rgb(FOND),
        xaxis=dict(title="Est (m)", showgrid=False, tickformat=".0f"),
        yaxis=dict(title="Nord (m)", showgrid=False, tickformat=".0f",
                   scaleanchor="x", scaleratio=1),
    )

    # Flèche nord (en haut à gauche de la carte, position fixe quel que soit le zoom)
    fig.add_annotation(
        x=0.04, y=0.96, ax=0, ay=55,
        xref="paper", yref="paper", axref="pixel", ayref="pixel",
        showarrow=True, arrowhead=2, arrowsize=1.4, arrowwidth=3, arrowcolor="white",
    )
    fig.add_annotation(
        x=0.04, y=0.995, xref="paper", yref="paper",
        text="<b>N</b>", showarrow=False, font=dict(size=20, color="white"),
    )
    return fig


def legende_carte(seuil: float):
    st.markdown(
        f"""
        <div style="display:flex;gap:22px;flex-wrap:wrap;font-size:0.9rem">
          <span><span style="display:inline-block;width:14px;height:14px;background:rgb(255,221,0);border-radius:3px;vertical-align:middle"></span> Déblais (TN au-dessus du projet)</span>
          <span><span style="display:inline-block;width:14px;height:14px;background:rgb(220,30,30);border-radius:3px;vertical-align:middle"></span> Remblais (TN sous le projet)</span>
          <span><span style="display:inline-block;width:14px;height:14px;background:rgb(130,130,130);border-radius:3px;vertical-align:middle"></span> Écart &lt; {seuil:.2f} m</span>
          <span><span style="display:inline-block;width:14px;height:14px;background:rgb(30,34,40);border-radius:3px;vertical-align:middle"></span> Hors données</span>
        </div>
        """,
        unsafe_allow_html=True,
    )


def surface(df: pd.DataFrame) -> float:
    """Surface (m²) de l'enveloppe convexe des points ; emprise rectangulaire à défaut."""
    try:
        from scipy.spatial import ConvexHull

        return float(ConvexHull(df[["Est", "Nord"]].to_numpy()).volume)  # en 2D, .volume = aire
    except Exception:
        x0, y0, x1, y1 = emprise(df)
        return float((x1 - x0) * (y1 - y0))


@st.cache_data(show_spinner=False)
def surface_3d(df: pd.DataFrame) -> float:
    """Surface développée (m²) du maillage triangulé en (X, Y, Z) : somme des aires des triangles 3D."""
    try:
        from scipy.spatial import Delaunay

        p = df[["Est", "Nord", "Altitude"]].to_numpy(dtype=float)
        tri = Delaunay(p[:, :2]).simplices
        a, b, c = p[tri[:, 0]], p[tri[:, 1]], p[tri[:, 2]]
        return float(0.5 * np.linalg.norm(np.cross(b - a, c - a), axis=1).sum())
    except Exception:
        return float("nan")


def contour_points(df: pd.DataFrame, mode: str = "convexe", facteur: float = 3.0):
    """Contour dessiné par les points (plan XY).

    mode « convexe » : enveloppe convexe (même emprise que la « Surface XY » affichée).
    mode « concave » : contour serré, issu d'une triangulation de Delaunay dont on retire les
    triangles à arête trop longue (> facteur × arête médiane) ; suit mieux la forme du nuage.
    Renvoie (xs, ys, aire_m2) – NaN entre deux segments –, ou None si le contour est impossible.
    """
    pts = df[["Est", "Nord"]].to_numpy(dtype=float)
    if len(pts) < 3:
        return None
    try:
        from scipy.spatial import ConvexHull, Delaunay

        if mode == "convexe":
            h = ConvexHull(pts)
            ring = pts[np.append(h.vertices, h.vertices[0])]
            return ring[:, 0], ring[:, 1], float(h.volume)

        tri = Delaunay(pts).simplices
        a, b, c = pts[tri[:, 0]], pts[tri[:, 1]], pts[tri[:, 2]]
        longueurs = np.stack([np.linalg.norm(b - a, axis=1),
                              np.linalg.norm(c - b, axis=1),
                              np.linalg.norm(a - c, axis=1)], axis=1)
        garde = longueurs.max(axis=1) <= facteur * np.median(longueurs)
        if not garde.any():
            return None
        tri, a, b, c = tri[garde], a[garde], b[garde], c[garde]
        aire = 0.5 * np.abs((b[:, 0] - a[:, 0]) * (c[:, 1] - a[:, 1])
                            - (b[:, 1] - a[:, 1]) * (c[:, 0] - a[:, 0])).sum()
        # Arêtes de bord = arêtes qui n'appartiennent qu'à un seul triangle conservé
        aretes = np.sort(np.concatenate([tri[:, [0, 1]], tri[:, [1, 2]], tri[:, [2, 0]]]), axis=1)
        uniques, nb = np.unique(aretes, axis=0, return_counts=True)
        bord = uniques[nb == 1]
        xs = np.full(len(bord) * 3, np.nan)
        ys = np.full(len(bord) * 3, np.nan)
        xs[0::3], xs[1::3] = pts[bord[:, 0], 0], pts[bord[:, 1], 0]
        ys[0::3], ys[1::3] = pts[bord[:, 0], 1], pts[bord[:, 1], 1]
        return xs, ys, float(aire)
    except Exception:
        return None


def appliquer_modifications(df: pd.DataFrame, cle_editeur: str):
    """Applique à df les cellules modifiées dans le tableau d'édition (état Streamlit de l'éditeur).

    df doit avoir un index 0..n-1 identique à celui donné au tableau d'édition.
    Renvoie (df modifié, liste des numéros de points modifiés).
    """
    etat = st.session_state.get(cle_editeur)
    out = df.copy()
    modifies = []
    if isinstance(etat, dict):
        for i, changements in etat.get("edited_rows", {}).items():
            i = int(i)
            if not 0 <= i < len(out):
                continue
            ok = False
            for col, val in changements.items():
                if col in REQUIRED and val is not None:
                    out.iloc[i, out.columns.get_loc(col)] = float(val)
                    ok = True
            if ok:
                modifies.append(i)
    return out, sorted(modifies)


def figure_points_2d(df: pd.DataFrame, contour=None, modifies=None) -> go.Figure:
    """Vue en plan des points : nuage coloré par altitude, contour optionnel, points modifiés cerclés."""
    df = df.assign(N=np.arange(len(df)))  # numéro du point = n° de ligne du tableau d'édition
    if len(df) > 20000:
        df = df.sample(20000, random_state=0)
    fig = go.Figure(go.Scattergl(
        x=df["Est"], y=df["Nord"], mode="markers", name="Points",
        marker=dict(size=7 if len(df) < 2000 else 3, color=df["Altitude"], colorscale="Viridis",
                    colorbar=dict(title="Alt. (m)", thickness=14)),
        customdata=np.stack([df["Altitude"], df["N"]], axis=1),
        hovertemplate=("Point n° %{customdata[1]:.0f}<br>Est : %{x:.2f} m<br>Nord : %{y:.2f} m"
                       "<br>Alt. : %{customdata[0]:.2f} m<extra></extra>"),
    ))
    if contour is not None:
        fig.add_trace(go.Scatter(x=contour[0], y=contour[1], mode="lines", name="Contour",
                                 line=dict(color="black", width=2), hoverinfo="skip"))
    if modifies:
        m = df[df["N"].isin(modifies)]
        fig.add_trace(go.Scatter(
            x=m["Est"], y=m["Nord"], mode="markers", name="Point modifié",
            marker=dict(size=14, color="rgba(0,0,0,0)", line=dict(color="red", width=2)),
            hoverinfo="skip"))
    fig.update_layout(
        height=380, margin=dict(l=0, r=0, t=10, b=0),
        xaxis=dict(title="Est (m)", showgrid=False),
        yaxis=dict(title="Nord (m)", showgrid=False, scaleanchor="x", scaleratio=1),
        legend=dict(orientation="h", y=1.02, x=0),
    )
    return fig


def figure_points_3d(df: pd.DataFrame) -> go.Figure:
    """Vue 3D des points (X, Y, Z) : relief du nuage importé."""
    if len(df) > 20000:
        df = df.sample(20000, random_state=0)
    fig = go.Figure(go.Scatter3d(
        x=df["Est"], y=df["Nord"], z=df["Altitude"], mode="markers",
        marker=dict(size=2, color=df["Altitude"], colorscale="Viridis", opacity=0.8),
        hovertemplate="Est : %{x:.2f} m<br>Nord : %{y:.2f} m<br>Alt. : %{z:.2f} m<extra></extra>",
    ))
    fig.update_layout(
        height=450, margin=dict(l=0, r=0, t=10, b=0),
        scene=dict(xaxis_title="Est (m)", yaxis_title="Nord (m)", zaxis_title="Altitude (m)",
                   aspectmode="data"),
    )
    return fig


def resume(df: pd.DataFrame, infos: dict):
    """Résumé compact du fichier importé : 2 lignes, plus les avertissements éventuels."""
    def esp(x, fmt=",.0f"):
        return f"{x:{fmt}}".replace(",", " ")

    # Ligne 1 : points retenus, lignes lues, format détecté
    forme = f"📐 {esp(len(df))} points ({esp(infos['lignes'])} lignes lues)"
    if infos.get("kml"):
        forme += " · KML (WGS84 lon, lat, alt)"
    else:
        forme += (f" · séparateur {infos['separateur']} · décimale « {infos['decimale']} » · "
                  f"{'avec' if infos.get('entete') else 'sans'} en-tête")
    st.caption(forme)

    # Ligne 2 : altitudes et surfaces
    s2d, s3d = surface(df), surface_3d(df)
    st.markdown(
        f"**Alt.** {df['Altitude'].min():.2f} → {df['Altitude'].max():.2f} m · "
        f"**Surface XY** {esp(s2d)} m² · "
        f"**Surface XYZ** {'—' if np.isnan(s3d) else esp(s3d)} m²",
        help="Surface XY : aire en plan de l'enveloppe convexe des points (X, Y). "
             "Surface XYZ : surface développée du maillage triangulé, en tenant compte des altitudes "
             "(toujours ≥ surface XY).",
    )

    # Avertissements regroupés en une seule ligne
    alertes = []
    if infos.get("alt_nulle"):
        alertes.append("aucune altitude (ou toutes à 0) dans le fichier : utilisez l'option « Altitudes » "
                       "sous le fichier (IGN, valeur constante ou saisie manuelle)")
    if infos["invalides"] or infos["doublons"]:
        alertes.append(f"{infos['invalides']} ligne(s) invalide(s) ignorée(s), "
                       f"{infos['doublons']} doublon(s) XY fusionné(s)")
    if alertes:
        st.caption("⚠️ " + " · ".join(alertes))
    if infos.get("avertissement"):
        st.caption(f"ℹ️ {infos['avertissement']}")


# ----------------------------------------------------------------------------
# Barre latérale
# ----------------------------------------------------------------------------
st.sidebar.header("⚙️ Paramètres")
choix = st.sidebar.radio(
    "Méthode de calcul",
    ("TIN (maillage triangulé)", "Grille (raster)"),
    help="TIN : plus précis, suit la topographie réelle. Grille : plus rapide sur de gros jeux de données.",
)
methode = "tin" if choix.startswith("TIN") else "grille"

resolution = 1.0
if methode == "grille":
    resolution = st.sidebar.slider("Résolution maximale de la grille (m)", 0.5, 5.0, 1.0, 0.1)
    st.sidebar.info(f"Cellules jusqu'à {resolution} m × {resolution} m ; "
                    "pas ajusté à l'emprise.")

st.sidebar.subheader("Système de coordonnées")
bloc_verif = st.sidebar.container()  # rempli plus bas, une fois les fichiers lus
mode_crs = st.sidebar.selectbox(
    "Coordonnées du fichier source",
    ("Détection automatique", "Projeté en mètres (Lambert-93, CC47, UTM, local)",
     "WGS84 lon/lat (EPSG:4326)"),
    index=0,  # défaut : Automatique
    help="Dans quel système sont exprimées les coordonnées de vos fichiers TN et projet. "
         "Le calcul de volumes exige des mètres : les coordonnées WGS84 (degrés) sont "
         "converties automatiquement vers la projection choisie ci-dessous. "
         "Des fichiers déjà en Lambert-93, CC47 ou UTM sont utilisés tels quels.",
)
inverser_latlon = st.sidebar.checkbox(
    "Colonnes en ordre latitude, longitude",
    disabled=mode_crs.startswith("Projeté"),
    help="À cocher si vos fichiers WGS84 sans en-tête (ou à en-tête non reconnu) sont au format "
         "lat, lon, altitude. Sans effet sur les KML et sur les fichiers dont l'en-tête est reconnu.",
)
choix_proj = st.sidebar.selectbox(
    "Coordonnées du fichier cible",
    ("UTM automatique",
     "Lambert-93 (EPSG:2154)",
     "CC47 – RGF93 / Conique conforme zone 7 (EPSG:3947)",
     "UTM 30N (EPSG:32630)", "UTM 31N (EPSG:32631)",
     "UTM 32N (EPSG:32632)", "Autre code EPSG…"),
    index=0,  # défaut : Automatique
    help="Fichiers WGS84 : projection métrique vers laquelle ils sont convertis pour le calcul. "
         "Fichiers déjà en mètres : projection d'origine de vos fichiers (nécessaire pour les liens "
         "de vérification sur carte). Lambert-93 : France entière. CC47 : bandes CC (zone 47°N, "
         "ex. Vendée). UTM automatique : fuseau calculé depuis le centre du fichier TN (fichiers WGS84 "
         "uniquement).",
)
epsg_saisi = ""
if choix_proj.startswith("Autre"):
    epsg_saisi = st.sidebar.text_input(
        "Code EPSG", "",
        help="Exemples : 2154 (Lambert-93), 3947 (CC47), 3812 (Lambert 2008, Belgique), 32633 (UTM 33N).",
    )

bloc_transfo = st.sidebar.container()  # rempli plus bas (zone de transformation de coordonnées)

st.sidebar.subheader("Coefficients")
foisonnement = st.sidebar.number_input(
    "Foisonnement des déblais (%)", 0.0, 60.0, 0.0, 1.0,
    help="Augmentation de volume des terres une fois excavées (ex. 15 % pour de l'argile).",
)
tassement = st.sidebar.number_input(
    "Tassement des remblais (%)", 0.0, 30.0, 0.0, 1.0,
    help="Réduction de volume des remblais après compactage.",
)
prix_m3 = st.sidebar.number_input("Coût de transport (€/m³, optionnel)", 0.0, 500.0, 0.0, 0.5)

st.sidebar.subheader("Carte")
seuil = st.sidebar.number_input(
    "Seuil d'écart négligeable (m)", 0.0, 1.0, 0.02, 0.01,
    help="Les écarts inférieurs à ce seuil apparaissent en gris sur la carte (n'influence pas les volumes).",
)

# ----------------------------------------------------------------------------
# En-tête et import
# ----------------------------------------------------------------------------
st.title("🏗️ Calcul de Cubature MNT")
st.caption("Importez le terrain naturel et le terrain projeté pour obtenir déblais, remblais et balance.")

bloc_transfo.subheader("Outils de transformation de coordonnées")
with bloc_transfo.expander("🔄 Transformation de coordonnées (France)"):
    st.caption("Convertissez un point ou un fichier entre les systèmes français : Lambert-93, "
               "zones CC42 à CC50, anciens Lambert (NTF), UTM 30N/31N/32N et WGS84 lon/lat.")
    c_src, c_dst = st.columns(2)
    with c_src:
        sys_src = st.selectbox("Système source", list(SYSTEMES_FRANCE), key="tr_src",
                               help="Système dans lequel sont exprimées les coordonnées à transformer.")
    with c_dst:
        sys_dst = st.selectbox("Système cible", list(SYSTEMES_FRANCE),
                               index=list(SYSTEMES_FRANCE).index("CC47 (EPSG:3947)"), key="tr_dst",
                               help="Système dans lequel exprimer le résultat.")
    ep_src, ep_dst = SYSTEMES_FRANCE[sys_src], SYSTEMES_FRANCE[sys_dst]
    nom_src = re.sub(r" \(EPSG:\d+\)$", "", sys_src)
    nom_dst = re.sub(r" \(EPSG:\d+\)$", "", sys_dst)
    if ep_src == ep_dst:
        st.warning("Le système source et le système cible sont identiques : rien à transformer.")
    if {ep_src, ep_dst} & EPSG_NTF:
        st.caption("⚠️ Changement de datum (NTF ⇄ RGF93) : la transformation passe par une grille de "
                   "paramètres (précision centimétrique si la grille est installée, sinon approximation "
                   "de l'ordre du mètre). Vérifiez le résultat avec les liens de vérification sur carte.")
    if ep_src == 4326 or ep_dst == 4326:
        st.caption("WGS84 : Est = longitude, Nord = latitude (degrés décimaux).")
    t_pt, t_fic = st.tabs(["Un point", "Fichier de points"])
    with t_pt:
        ce, cn = st.columns(2)
        unite_src = "°" if ep_src == 4326 else "m"
        e_in = ce.number_input(f"Est {nom_src} ({unite_src})", value=0.0, step=1.0,
                               format="%.6f" if ep_src == 4326 else "%.3f", key="tr_e")
        n_in = cn.number_input(f"Nord {nom_src} ({unite_src})", value=0.0, step=1.0,
                               format="%.6f" if ep_src == 4326 else "%.3f", key="tr_n")
        if (e_in or n_in) and ep_src != ep_dst:
            try:
                # Suggestion de zone CC : chaque zone CC couvre une bande de 2° de latitude
                # (CC47 = 46° à 48° N) ; la latitude du point donne la bande adaptée
                if sys_dst.startswith("CC"):
                    from pyproj import Transformer

                    _, lat_pt = Transformer.from_crs(ep_src, 4326, always_xy=True).transform(e_in, n_in)
                    zone_pt = int(round(lat_pt))
                    suggeree = f"CC{zone_pt} (EPSG:{3900 + zone_pt})"
                    if 42 <= zone_pt <= 50 and abs(lat_pt - zone_pt) <= 1.0 and sys_dst != suggeree:
                        st.caption(f"💡 D'après la latitude ({lat_pt:.3f}°), la zone adaptée à ce point "
                                   f"est **CC{zone_pt}** : sélectionnez-la comme système cible.")
                r = transformer_points(pd.DataFrame({"Est": [e_in], "Nord": [n_in]}), ep_src, ep_dst)
                x_out, y_out = float(r["Est"].iloc[0]), float(r["Nord"].iloc[0])
                if np.isfinite(x_out) and np.isfinite(y_out):
                    unite_dst = "°" if ep_dst == 4326 else "m"
                    ro, rn = st.columns(2)
                    ro.markdown(f"**Est {nom_dst} ({unite_dst})**")
                    ro.code(f"{x_out:.6f}" if ep_dst == 4326 else f"{x_out:.3f}", language=None)
                    rn.markdown(f"**Nord {nom_dst} ({unite_dst})**")
                    rn.code(f"{y_out:.6f}" if ep_dst == 4326 else f"{y_out:.3f}", language=None)
                else:
                    st.warning("Coordonnées hors du domaine de validité de la projection.")
            except ImportError:
                st.error("❌ La transformation nécessite la bibliothèque `pyproj` (pip install pyproj).")
            except Exception as e:
                st.error(f"❌ {e}")
    with t_fic:
        f_tr = st.file_uploader("Fichier Est;Nord;Altitude (CSV ou TXT)", type=["csv", "txt"], key="tr_fic")
        if f_tr is not None:
            try:
                d_in, i_in = lire_points(f_tr)
                if ep_src == 4326:
                    st.caption("Fichier WGS84 : le lecteur place la longitude dans « Est » et la latitude "
                               "dans « Nord » (en-tête lon/lat reconnu ; à défaut, ordre lon, lat, alt).")
                d_out = transformer_points(d_in, ep_src, ep_dst)
                st.success(f"✅ {len(d_out)} point(s) transformé(s) : {nom_src} → {nom_dst}")
                if i_in["invalides"] or i_in["doublons"]:
                    st.caption(f"⚠️ {i_in['invalides']} ligne(s) invalide(s) ignorée(s), "
                               f"{i_in['doublons']} doublon(s) XY fusionné(s).")
                st.dataframe(
                    d_out[REQUIRED], use_container_width=True, height=250,
                    column_config={
                        "Est": st.column_config.NumberColumn("Est", format="%.3f"),
                        "Nord": st.column_config.NumberColumn("Nord", format="%.3f"),
                        "Altitude": st.column_config.NumberColumn("Altitude", format="%.2f"),
                    },
                )
                nom_sortie = f_tr.name.rsplit(".", 1)[0] + f"_{nom_dst}.csv"
                st.download_button(
                    f"📥 Télécharger en {nom_dst} (CSV)",
                    d_out[REQUIRED].to_csv(index=False, sep=";", float_format="%.3f").encode("utf-8-sig"),
                    file_name=nom_sortie, mime="text/csv",
                )
            except ImportError:
                st.error("❌ La transformation nécessite la bibliothèque `pyproj` (pip install pyproj).")
            except Exception as e:
                st.error(f"❌ {f_tr.name} : {e}")

col1, col2 = st.columns(2)
donnees = {}
cols = (("tn", col1, "1. Terrain naturel (TN)"), ("proj", col2, "2. Terrain projeté"))

# Phase 1 : upload et lecture brute
MAX_EDITION = 5000  # au-delà, la saisie manuelle point par point n'est plus proposée
bruts = {}
fichiers = {}
for cle, col, titre in cols:
    with col:
        st.subheader(titre)
        fichiers[cle] = st.file_uploader(f"Fichier {titre}", type=["csv", "txt", "kml", "dxf", "xml"], key=cle,
                                         label_visibility="collapsed")
        if fichiers[cle] is not None:
            try:
                if fichiers[cle].name.lower().endswith((".dxf", ".xml")):
                    bruts[cle] = lire_cao(fichiers[cle], cle)
                else:
                    bruts[cle] = lire_points(fichiers[cle])
            except Exception as e:
                st.error(f"❌ {fichiers[cle].name} : {e}")

# Accueil sans fichier : deux tableaux modifiables en coordonnées locales, utilisés pour le calcul
POINTS_DEFAUT = {
    "tn": [(1000, 2000, 100), (1020, 2000, 101), (1020, 2020, 102), (1000, 2020, 101)],
    "proj": [(1000, 2000, 101), (1020, 2000, 101), (1020, 2020, 101), (1000, 2020, 101)],
}


class PointsLocaux:
    name = "Points locaux"
    size = 0


if all(f is None for f in fichiers.values()):
    for cle, col, _titre in cols:
        with col:
            st.caption("Coordonnées locales (m) : modifiez les valeurs ou ajoutez des lignes.")
            saisie = st.data_editor(
                pd.DataFrame(POINTS_DEFAUT[cle], columns=REQUIRED, dtype=float),
                num_rows="dynamic", hide_index=True, use_container_width=True, key=f"local_{cle}",
                column_config={c: st.column_config.NumberColumn(c, format="%.2f") for c in REQUIRED})
            try:
                bruts[cle] = _finaliser(saisie, {
                    "separateur": "—", "decimale": ".", "entete": False, "avertissement": None,
                    "kml": False, "projete": True, "local": True, "entete_reconnu": True,
                    "alt_nulle": False})
                fichiers[cle] = PointsLocaux()
            except ValueError as e:
                st.error(f"❌ {e}")

# Phase 2 : détection WGS84 et conversion vers une projection commune (même CRS pour les 2 fichiers)
def est_wgs84(df, infos):
    if infos.get("kml"):
        return True  # un KML est toujours en WGS84
    if infos.get("projete"):
        return False  # DXF / LandXML : coordonnées en mètres
    if mode_crs.startswith("WGS84"):
        return True
    if mode_crs.startswith("Projeté"):
        return False
    return semble_wgs84(df)


epsg_cible = None
conversions = {c: est_wgs84(b[0], b[1]) for c, b in bruts.items()}
if any(conversions.values()):
    if inverser_latlon:
        for c, b in bruts.items():
            # Un KML est toujours lon, lat ; un en-tête reconnu fixe déjà l'ordre des colonnes
            if conversions[c] and not b[1].get("kml") and not b[1].get("entete_reconnu"):
                b[0].rename(columns={"Est": "Nord", "Nord": "Est"}, inplace=True)
    if "EPSG:" in choix_proj:
        epsg_cible = int(choix_proj.split("EPSG:")[1].rstrip(")"))
    elif epsg_saisi.strip().isdigit():
        epsg_cible = int(epsg_saisi.strip())
    else:
        ref = bruts["tn"][0] if conversions.get("tn") else next(
            b[0] for c, b in bruts.items() if conversions[c])
        epsg_cible = epsg_utm(ref["Est"].mean(), ref["Nord"].mean())

if epsg_cible is None:  # fichiers déjà en mètres : la projection choisie est leur système d'origine
    if "EPSG:" in choix_proj:
        epsg_cible = int(choix_proj.split("EPSG:")[1].rstrip(")"))
    elif epsg_saisi.strip().isdigit():
        epsg_cible = int(epsg_saisi.strip())

# Phase 2b : bandeau système (juste sous le fichier chargé) puis choix des altitudes
for cle, col, titre in cols:
    if cle not in bruts or bruts[cle][1].get("local"):
        continue
    df0, infos0 = bruts[cle]
    nom = fichiers[cle].name
    with col:
        origine = "détecté" if mode_crs.startswith("Détection") else "choisi"
        if conversions[cle]:
            st.success(f"Système {origine} : WGS84 (EPSG:4326) → EPSG:{epsg_cible} (m)")
        else:
            src = f"EPSG:{epsg_cible}" if epsg_cible else "projection non précisée"
            st.success(f"Système {origine} : mètres ({src}) → utilisé tel quel")
        mode_alt = st.radio(
            "Altitudes", ("Du fichier", "Valeur constante", "Saisie manuelle", "IGN"),
            key=f"altmode_{cle}", horizontal=True,
            help="Du fichier : altitudes lues telles quelles. Valeur constante : une même altitude pour tous "
                 "les points (plateforme plane, KML sans altitude). Saisie manuelle : modifier chaque point "
                 "(Est, Nord, Altitude) dans un tableau. IGN : altitudes récupérées depuis le service altimétrique "
                 "de l'IGN (France), pour tout format de fichier ; elles remplacent celles du fichier.",
        )
        valeur_alt = 0.0
        if mode_alt == "Valeur constante":
            valeur_alt = st.number_input("Altitude appliquée à tous les points (m)", value=0.0,
                                         step=0.1, format="%.2f", key=f"altval_{cle}")
        # Fichier sans altitude : récupération IGN proposée dans tous les modes
        # (le tableau d'édition manuelle est alors pré-rempli) ; en valeur constante,
        # le choix de source est conservé mais la constante prime sur les altitudes
        # Tous formats : KML, fichiers WGS84 ou fichiers en coordonnées projetées (projection requise)
        sans_alt = bool((df0["Altitude"] == 0).all())
        if sans_alt or mode_alt == "IGN":
            df0, infos0 = proposer_altitudes_ign(
                df0, infos0, cle, fichiers[cle], wgs84=bool(conversions[cle]),
                epsg_src=None if conversions[cle] else epsg_cible,
                remplace=(mode_alt == "IGN" and not sans_alt))
        if mode_alt == "Valeur constante":
            df0 = df0.assign(Altitude=float(valeur_alt))
            infos0 = {**infos0, "alt_nulle": False}
        elif mode_alt == "Saisie manuelle":
            if len(df0) > MAX_EDITION:
                st.warning(f"Saisie manuelle limitée à {MAX_EDITION} points "
                           f"(fichier : {len(df0)}). Altitudes du fichier conservées.")
            else:
                with st.expander("Saisir / modifier les points (coordonnées et altitudes)", expanded=True):
                    edite = st.data_editor(
                        df0[REQUIRED], use_container_width=True, height=250,
                        num_rows="fixed",
                        key=f"ed_{cle}_{fichiers[cle].name}_{fichiers[cle].size}",
                        column_config={
                            "Est": st.column_config.NumberColumn("Est", format="%.6f"),
                            "Nord": st.column_config.NumberColumn("Nord", format="%.6f"),
                            "Altitude": st.column_config.NumberColumn("Altitude (m)", format="%.2f"),
                        },
                    )
                df0 = edite.dropna()
                if len(df0) < 3:
                    raise ValueError("Moins de 3 points valides : impossible de calculer un MNT.")
                infos0 = {**infos0, "alt_nulle": False}
        # Translation globale : décalage dX/dY/dZ appliqué à tous les points du fichier
        with st.expander("Déplacer les points (translation dX, dY, dZ)"):
            tdx, tdy, tdz = st.columns(3)
            d_x = tdx.number_input("Δ Est (dX)", value=0.0, step=1.0, format="%.3f",
                                   key=f"depx_{cle}",
                                   help="Décalage ajouté à tous les points, dans l'unité du fichier "
                                        "(mètres, ou degrés pour un fichier WGS84 avant conversion).")
            d_y = tdy.number_input("Δ Nord (dY)", value=0.0, step=1.0, format="%.3f",
                                   key=f"depy_{cle}",
                                   help="Décalage ajouté à tous les points, dans l'unité du fichier.")
            d_z = tdz.number_input("Δ Altitude (dZ)", value=0.0, step=0.1, format="%.3f",
                                   key=f"depz_{cle}",
                                   help="Décalage ajouté à toutes les altitudes (m).")
        if d_x or d_y or d_z:
            df0 = df0.assign(Est=df0["Est"] + float(d_x), Nord=df0["Nord"] + float(d_y),
                             Altitude=df0["Altitude"] + float(d_z))
            st.caption(f"↔️ Translation appliquée : dX {d_x:+.3f}, dY {d_y:+.3f}, dZ {d_z:+.3f}")
        bruts[cle] = (df0, infos0)

# Vérification de l'emplacement en amont : indépendante du choix ci-dessous (on teste les systèmes
# plausibles), pour voir sur carte où tombent les fichiers AVANT de choisir le système de coordonnées
with bloc_verif:
    if not bruts:
        st.markdown("[Google Maps](https://www.google.com/maps), "
                    "[Plans](https://maps.apple.com/) et "
                    "[Google Earth](https://earth.google.com/web/)")
    for cle, _, _titre in cols:
        if cle not in bruts or bruts[cle][1].get("local"):
            continue
        df_b, infos_b = bruts[cle]
        nom_c = "TN" if cle == "tn" else "Projet"
        wgs_probable = bool(infos_b.get("kml")) or semble_wgs84(df_b)
        cands = candidats_position(df_b, wgs_probable, None if wgs_probable else epsg_cible)
        if not cands:
            st.markdown(f"**{nom_c}** : aucune position plausible trouvée — vérifiez le format du fichier.")
        for lib, centre in cands:
            afficher_liens(nom_c, centre, lib)
    if bruts:
        st.write("Choisissez le système de coordonnées.")

# Phase 3 : affichage
for cle, col, titre in cols:
    if cle not in bruts:
        continue
    df, infos = bruts[cle]
    nom = fichiers[cle].name
    with col:
        try:
            if conversions[cle]:
                df = wgs84_vers_metres(df, epsg_cible)
            df = df.reset_index(drop=True)
            # Modifications faites dans l'onglet « Modifier les points » : appliquées avant tout calcul.
            # La clé dépend du contenu des données : si le fichier, la projection ou la translation
            # changent, les modifications sont réinitialisées (sinon elles viseraient d'autres points).
            n_reset = st.session_state.get(f"edreset_{cle}", 0)
            empreinte = int(pd.util.hash_pandas_object(df[REQUIRED], index=False).sum()) & 0xFFFFFFFF
            cle_ed = f"edpts_{cle}_{nom}_{empreinte:x}_{n_reset}"
            df_orig = df
            df, modifies = appliquer_modifications(df_orig, cle_ed)
            donnees[cle] = (nom, df, infos)
            resume(df, infos)
            if modifies:
                st.caption(f"✏️ {len(modifies)} point(s) modifié(s) dans « Forme des points importés » "
                           "(pris en compte dans les calculs).")
            # Aperçu graphique : la forme dessinée par les points, en plan et en 3D
            with st.expander("🗺️ Forme des points importés", expanded=False):
                vue2d, vue3d, vue_ed = st.tabs(
                    ["Vue en plan (X, Y)", "Vue 3D (X, Y, Z)", "Modifier les points"])
                with vue2d:
                    choix_c = st.radio(
                        "Contour", ("Aucun", "Enveloppe convexe", "Contour serré (concave)"),
                        index=1, horizontal=True, key=f"contour_{cle}",
                        help="Enveloppe convexe : plus petit polygone convexe contenant tous les points "
                             "(c'est l'emprise de la « Surface XY »). Contour serré : suit la forme réelle "
                             "du nuage. Affichage seulement, il ne modifie pas les calculs.")
                    facteur = 3.0
                    if choix_c.startswith("Contour serré"):
                        facteur = st.slider(
                            "Longueur maximale des arêtes (× l'arête médiane)", 1.5, 10.0, 3.0, 0.5,
                            key=f"contourfact_{cle}",
                            help="Petit : contour très serré (peut se découper en îlots). "
                                 "Grand : tend vers l'enveloppe convexe.")
                    contour = None
                    if choix_c != "Aucun":
                        contour = contour_points(
                            df, "convexe" if choix_c.startswith("Enveloppe") else "concave", facteur)
                        if contour is None:
                            st.warning("Contour impossible avec ces points (moins de 3 points ou alignés).")
                        else:
                            st.caption(f"Surface délimitée par le contour : {contour[2]:,.0f} m²"
                                       .replace(",", " "))
                    st.plotly_chart(figure_points_2d(df, contour, modifies), use_container_width=True)
                with vue3d:
                    st.plotly_chart(figure_points_3d(df), use_container_width=True)
                with vue_ed:
                    if len(df_orig) > MAX_EDITION:
                        st.info(f"Modification point par point limitée à {MAX_EDITION} points "
                                f"(fichier : {len(df_orig)}).")
                    else:
                        st.caption("Modifie l'altitude d'un point en double-cliquant sur sa cellule. "
                                   "Le numéro de la 1re colonne est celui affiché au survol du point "
                                   "sur la vue en plan ; les points modifiés sont cerclés en rouge.")
                        xy_libres = st.checkbox("Modifier aussi Est / Nord", key=f"edxy_{cle}")
                        st.data_editor(
                            df_orig[REQUIRED], key=cle_ed, use_container_width=True, height=300,
                            num_rows="fixed", disabled=[] if xy_libres else ["Est", "Nord"],
                            column_config={
                                "Est": st.column_config.NumberColumn("Est", format="%.3f"),
                                "Nord": st.column_config.NumberColumn("Nord", format="%.3f"),
                                "Altitude": st.column_config.NumberColumn("Altitude (m)", format="%.2f"),
                            },
                        )
                        st.button(
                            "↩️ Annuler toutes les modifications", key=f"edbtn_{cle}",
                            disabled=not modifies,
                            on_click=lambda k=f"edreset_{cle}": st.session_state.update(
                                {k: st.session_state.get(k, 0) + 1}))
            # Tableau récapitulatif masqué en saisie manuelle : redondant avec le tableau d'édition
            if not infos.get("local") and st.session_state.get(f"altmode_{cle}", "Du fichier") != "Saisie manuelle":
                st.dataframe(
                    df[REQUIRED],
                    use_container_width=True,
                    height=250,
                    column_config={
                        "Est": st.column_config.NumberColumn("Est", format="%.3f"),
                        "Nord": st.column_config.NumberColumn("Nord", format="%.3f"),
                        "Altitude": st.column_config.NumberColumn("Altitude", format="%.2f"),
                    },
                )
        except ImportError:
            st.error("❌ La conversion WGS84 nécessite la bibliothèque `pyproj` (pip install pyproj).")
        except Exception as e:
            st.error(f"❌ {nom} : {e}")

pret = "tn" in donnees and "proj" in donnees

if not pret:
    with st.expander("Format attendu"):
        st.markdown("**Coordonnées projetées (mètres)**")
        st.code("Est;Nord;Altitude\n651234,50;6861234,25;102,35\n651235,50;6861234,25;102,41", language="text")
        st.markdown("**Coordonnées WGS84 (degrés)**")
        st.code("lon;lat;alt\n2,352200;48,856600;35,20\n2,352210;48,856600;35,26", language="text")
        st.code("lat;lon;alt\n48,856600;2,352200;35,20\n48,856600;2,352210;35,26", language="text")
        st.caption("Les fichiers KML (points, lignes ou polygones) sont aussi acceptés : toujours en WGS84 "
                   "lon, lat, altitude ; sans altitude, elle vaut 0 → utilisez l'option « Altitudes » "
                   "(IGN, valeur constante ou saisie manuelle). Un fichier texte à 2 colonnes seulement "
                   "(Est;Nord) est accepté de même ; pour l'IGN en coordonnées projetées, choisissez "
                   "d'abord la projection dans la barre latérale.")
        st.caption("Séparateur `,` `;` tabulation ou espace, virgule ou point décimal : détectés automatiquement. "
                   "Les colonnes sont reconnues par leur nom (Est/X/lon, Nord/Y/lat, Altitude/Z/alt) : "
                   "l'ordre lat, lon fonctionne donc avec un en-tête. "
                   "L'en-tête est facultatif (une ligne de titres, éventuellement précédée de #) : s'il n'est pas reconnu, "
                   "ou s'il n'y en a pas, les 3 dernières colonnes sont lues comme Est/lon, Nord/lat, Altitude ; "
                   "s'ils sont au format lat, lon, altitude, cochez « Colonnes en ordre latitude, longitude » dans la barre latérale.")

# ----------------------------------------------------------------------------
# Contrôles de cohérence
# ----------------------------------------------------------------------------
if pret:
    _, df_tn, _ = donnees["tn"]
    _, df_proj, _ = donnees["proj"]
    taux = recouvrement(df_tn, df_proj)
    if taux < 0.05:
        st.error("❌ Les deux emprises ne se recouvrent pas : vérifiez le système de coordonnées.")
    elif taux < 0.9:
        st.warning(f"⚠️ Le TN ne couvre que {taux:.0%} de l'emprise du projet : les volumes seront partiels.")

# Épaisseur de couche : décalage altimétrique appliqué aux altitudes de chaque terrain avant le calcul
epaisseurs = {"tn": 0.0, "proj": 0.0}
if pret:
    e_tn, e_proj = st.columns(2)
    with e_tn:
        epaisseurs["tn"] = st.number_input(
            "Épaisseur ajoutée (+) ou retranchée (−) aux altitudes — TN (m)",
            value=0.0, step=0.05, format="%.2f", key="epais_tn",
            help="Décale toutes les altitudes du terrain naturel : ex. −0,30 m pour retrancher une couche "
                 "(décapage de terre végétale), +0,10 m pour l'ajouter.",
        )
    with e_proj:
        epaisseurs["proj"] = st.number_input(
            "Épaisseur ajoutée (+) ou retranchée (−) aux altitudes — Projet (m)",
            value=0.0, step=0.05, format="%.2f", key="epais_proj",
            help="Décale toutes les altitudes du terrain projeté : ex. −0,30 m pour retrancher une couche, "
                 "+0,10 m pour l'ajouter.",
        )
    if epaisseurs["tn"]:
        df_tn = df_tn.assign(Altitude=df_tn["Altitude"] + float(epaisseurs["tn"]))
    if epaisseurs["proj"]:
        df_proj = df_proj.assign(Altitude=df_proj["Altitude"] + float(epaisseurs["proj"]))

# ----------------------------------------------------------------------------
# Calcul
# ----------------------------------------------------------------------------
if st.button("🚀 Lancer le calcul", type="primary", disabled=not pret):
    try:
        with st.spinner("Calcul en cours..."):
            deb, rem = calculer(df_tn, df_proj, methode, resolution)
            try:
                res_carte = resolution_carte(df_tn, df_proj, methode, resolution)
                ecarts = (*calculer_ecarts(df_tn, df_proj, res_carte), res_carte)
            except Exception as e_carte:
                ecarts = None
                st.warning(f"Carte indisponible : {e_carte}")

        def _desc_altitudes(cle, epais):
            """Description du mode d'altitudes : du fichier / constante / IGN / épaisseur."""
            mode = st.session_state.get(f"altmode_{cle}", "Du fichier")
            parts = [mode]
            if fichiers[cle] is not None:
                f = fichiers[cle]
                cle_alt = f"altign_{cle}_{f.name}_{f.size}"
                if cle_alt in st.session_state:
                    parts.append(f"altitudes IGN ({st.session_state[cle_alt][0]})")
            if epais:
                parts.append(f"épaisseur {epais:+.2f} m")
            return " — ".join(parts)

        st.session_state["resultat"] = {
            "deblais": float(deb), "remblais": float(rem), "ecarts": ecarts,
            "methode": choix, "resolution": resolution,
            "tn": donnees["tn"][0], "proj": donnees["proj"][0],
            "epaisseurs": {"TN": epaisseurs["tn"], "Projet": epaisseurs["proj"]},
            "altitudes": {"TN": _desc_altitudes("tn", epaisseurs["tn"]),
                          "Projet": _desc_altitudes("proj", epaisseurs["proj"])},
            # Les 4 tables de points pour le rapport (TN / Projet, avec / sans épaisseur)
            "points": {
                "TN — sans épaisseur": df_tn.assign(
                    Altitude=df_tn["Altitude"] - float(epaisseurs["tn"]))[REQUIRED],
                "TN — avec épaisseur": df_tn[REQUIRED],
                "Projet — sans épaisseur": df_proj.assign(
                    Altitude=df_proj["Altitude"] - float(epaisseurs["proj"]))[REQUIRED],
                "Projet — avec épaisseur": df_proj[REQUIRED],
            },
            # Emprises et altitudes de chaque terrain, avec et sans épaisseur (pour le rapport)
            "bornes": {
                lib: {
                    "est": (float(dfc["Est"].min()), float(dfc["Est"].max())),
                    "nord": (float(dfc["Nord"].min()), float(dfc["Nord"].max())),
                    "alt_sans": (float((dfc["Altitude"] - float(e)).min()),
                                 float((dfc["Altitude"] - float(e)).max())),
                    "alt_avec": (float(dfc["Altitude"].min()), float(dfc["Altitude"].max())),
                }
                for lib, dfc, e in (("TN", df_tn, epaisseurs["tn"]), ("Projet", df_proj, epaisseurs["proj"]))
            },
            "centres": {
                "TN": centre_wgs84(donnees["tn"][1], epsg_cible),
                "Projet": centre_wgs84(donnees["proj"][1], epsg_cible),
            },
        }
    except Exception as e:
        st.error(f"❌ Une erreur est survenue : {e}")

# ----------------------------------------------------------------------------
# Résultats (conservés dans la session : pas de perte au changement de paramètre)
# ----------------------------------------------------------------------------
res = st.session_state.get("resultat")
if res:
    st.divider()
    st.subheader("📊 Résultats")

    deb = res["deblais"]
    rem = res["remblais"]
    deb_f = deb * (1 + foisonnement / 100)
    rem_t = rem * (1 + tassement / 100)  # volume à approvisionner
    balance = deb_f - rem_t

    k1, k2, k3 = st.columns(3)
    k1.metric("Déblais", f"{deb:,.2f} m³".replace(",", " "), help="Terrain à enlever (foisonné ci-dessous)")
    k2.metric("Remblais", f"{rem:,.2f} m³".replace(",", " "), help="Terrain à ajouter")
    k3.metric("Balance — " + ("Volume à évacuer" if balance > 0 else "Volume à apporter"),
              f"{balance:,.2f} m³".replace(",", " "),
              help="Déblais foisonnés − remblais tassés")

    # Surface réellement utilisée pour le calcul : zone commune au TN et au projet
    # (cellules où l'écart TN − projet est défini), pas la surface de chaque fichier.
    surface_calcul = None
    if res.get("ecarts") is not None:
        _, _, diff_s, pas_s = res["ecarts"]
        surface_calcul = float(np.count_nonzero(~np.isnan(diff_s)) * pas_s ** 2)
        st.metric("Surface de calcul", f"{surface_calcul:,.0f} m²".replace(",", " "),
                  help="Zone commune au TN et au projet, sur laquelle les déblais et remblais sont calculés "
                       "(intersection des deux surfaces, estimée sur la grille de la carte).")

    if foisonnement or tassement:
        c1, c2 = st.columns(2)
        c1.metric("Déblais foisonnés", f"{deb_f:,.2f} m³".replace(",", " "))
        c2.metric("Remblais à approvisionner", f"{rem_t:,.2f} m³".replace(",", " "))

    if prix_m3 > 0:
        st.metric("Coût de transport estimé", f"{abs(balance) * prix_m3:,.0f} €".replace(",", " "),
                  help="Calculé sur le volume absolu de la balance.")

    if res.get("centres"):
        st.markdown("##### 📍 Vérifier l'emplacement")
        lc = st.columns(len(res["centres"]))
        for colonne, (nom_c, centre) in zip(lc, res["centres"].items()):
            with colonne:
                afficher_liens(nom_c, centre)

    ecarts = res.get("ecarts")
    if ecarts is not None:
        xi, yi, diff, res_carte = ecarts
        valid = ~np.isnan(diff)
        cell = res_carte ** 2

        st.subheader("🗺️ Carte des déblais / remblais")
        m1, m2, m3, m4 = st.columns(4)
        m1.metric("Surface en déblai", f"{np.count_nonzero(valid & (diff > seuil)) * cell:,.0f} m²".replace(",", " "))
        m2.metric("Surface en remblai", f"{np.count_nonzero(valid & (diff < -seuil)) * cell:,.0f} m²".replace(",", " "))
        m3.metric("Déblai max", f"{max(0.0, float(np.nanmax(diff))):.2f} m" if valid.any() else "—")
        m4.metric("Remblai max", f"{max(0.0, -float(np.nanmin(diff))):.2f} m" if valid.any() else "—")

        st.plotly_chart(figure_carte(xi, yi, diff, seuil), use_container_width=True)
        legende_carte(seuil)
        st.caption(
            f"Est : {xi.min():.1f} → {xi.max():.1f} m · Nord : {yi.min():.1f} → {yi.max():.1f} m · "
            f"cellules de {res_carte:.2f} m · molette pour zoomer, glisser pour se déplacer, survol pour lire l'écart · plus la couleur est vive, plus l'épaisseur est grande."
        )

        # Export vers ZWCAD : script .scr qui redessine limite déblai/remblai, contours et points
        with st.expander("📐 Exporter vers ZWCAD (script .scr)"):
            elements = st.multiselect(
                "Éléments à dessiner",
                ["Zones de déblai (contours fermés)", "Zones de remblai (contours fermés)",
                 "Limite déblai / remblai (écart 0)", "Contour du TN", "Contour du projet",
                 "Points du TN (3D)", "Points du projet (3D)"],
                default=["Zones de déblai (contours fermés)", "Zones de remblai (contours fermés)",
                         "Limite déblai / remblai (écart 0)", "Contour du TN", "Contour du projet"],
                key="zw_elements",
            )
            forme_contour = st.radio("Forme des contours", ("Enveloppe convexe", "Contour serré (concave)"),
                                     horizontal=True, key="zw_contour")
            mode_c = "convexe" if forme_contour.startswith("Enveloppe") else "concave"
            choix_alt = st.radio(
                "Altitudes exportées", ("Finales (épaisseur incluse, celles du calcul)", "Sans épaisseur"),
                horizontal=True, key="zw_alt",
                help="Dans les deux cas, les points sont ceux modifiés dans l'appli (altitudes éditées, "
                     "translation dX/dY/dZ). « Sans épaisseur » retire l'épaisseur de couche saisie pour le calcul.")
            suffixe = "avec épaisseur" if choix_alt.startswith("Finales") else "sans épaisseur"
            pts_res = res.get("points", {})
            tn_pts = pts_res.get(f"TN — {suffixe}")
            pr_pts = pts_res.get(f"Projet — {suffixe}")
            couches = []
            # Zones : mêmes critères que la carte et les surfaces affichées (écart > seuil)
            if "Zones de déblai (contours fermés)" in elements and tn_pts is not None:
                couches.append({"nom": "CUB_ZONE_DEBLAI", "couleur": 2,
                                "polylignes": polylignes_3d(zones_ecart(xi, yi, diff, seuil, +1), tn_pts)})
            if "Zones de remblai (contours fermés)" in elements and tn_pts is not None:
                couches.append({"nom": "CUB_ZONE_REMBLAI", "couleur": 1,
                                "polylignes": polylignes_3d(zones_ecart(xi, yi, diff, seuil, -1), tn_pts)})
            if "Limite déblai / remblai (écart 0)" in elements and tn_pts is not None:
                # Polyligne 3D : l'altitude est celle du terrain naturel le long de la limite
                couches.append({"nom": "CUB_LIMITE_ZERO", "couleur": 6,
                                "polylignes": polylignes_3d(lignes_de_niveau(xi, yi, diff, 0.0), tn_pts)})
            if "Contour du TN" in elements and tn_pts is not None:
                couches.append({"nom": "CUB_TN_CONTOUR", "couleur": 3,
                                "polylignes": polylignes_3d(contour_polylignes(tn_pts, mode_c), tn_pts)})
            if "Contour du projet" in elements and pr_pts is not None:
                couches.append({"nom": "CUB_PROJET_CONTOUR", "couleur": 5,
                                "polylignes": polylignes_3d(contour_polylignes(pr_pts, mode_c), pr_pts)})
            if "Points du TN (3D)" in elements and tn_pts is not None:
                couches.append({"nom": "CUB_TN_POINTS", "couleur": 3, "points": tn_pts[REQUIRED].to_numpy()})
            if "Points du projet (3D)" in elements and pr_pts is not None:
                couches.append({"nom": "CUB_PROJET_POINTS", "couleur": 5, "points": pr_pts[REQUIRED].to_numpy()})
            n_lignes = sum(len(c.get("polylignes", [])) for c in couches)
            n_points = sum(len(c["points"]) for c in couches if c.get("points") is not None)
            if any(c["nom"] == "CUB_LIMITE_ZERO" and not c["polylignes"] for c in couches):
                st.caption("ℹ️ Aucune limite déblai/remblai : l'écart ne change pas de signe sur l'emprise.")
            vides = [c["nom"] for c in couches if c["nom"].startswith("CUB_ZONE") and not c["polylignes"]]
            if vides:
                st.caption(f"ℹ️ Aucune zone pour : {', '.join(vides)} (écart inférieur au seuil de "
                           f"{seuil:.2f} m partout).")
            st.caption(f"{n_lignes} polyligne(s) 3D et {n_points} point(s) 3D seront dessinés, en coordonnées "
                       "identiques à celles des fichiers (même système que votre dessin ZWCAD). "
                       "Dans ZWCAD : commande SCRIPT, puis choisir le fichier téléchargé.")
            st.download_button(
                "📥 Télécharger le script ZWCAD (.scr)",
                construire_scr(couches).encode("ascii", errors="replace"),
                file_name="cubature_zwcad.scr", mime="text/plain",
                disabled=not couches,
            )

    b = res.get("bornes", {})

    def plage(t):
        return "—" if not t else f"{t[0]:,.3f} → {t[1]:,.3f}".replace(",", " ")

    rapport = pd.DataFrame(
        {
            "Paramètre": ["Fichier TN", "Fichier projet", "Méthode", "Résolution (m)",
                          "Épaisseur TN (m)", "Épaisseur projet (m)",
                          "Altitudes TN", "Altitudes Projet",
                          "TN — Emprise Est (m)", "TN — Emprise Nord (m)",
                          "TN — Altitudes sans épaisseur (m)", "TN — Altitudes avec épaisseur (m)",
                          "Projet — Emprise Est (m)", "Projet — Emprise Nord (m)",
                          "Projet — Altitudes sans épaisseur (m)", "Projet — Altitudes avec épaisseur (m)",
                          "Déblais (m³)", "Remblais (m³)", "Foisonnement (%)", "Tassement (%)",
                          "Déblais foisonnés (m³)", "Remblais à approvisionner (m³)", "Balance (m³)",
                          "Surface de calcul (m²)"],
            "Valeur": [res["tn"], res["proj"], res["methode"],
                       res["resolution"] if res["methode"].startswith("Grille") else "—",
                       res.get("epaisseurs", {}).get("TN", 0.0), res.get("epaisseurs", {}).get("Projet", 0.0),
                       res.get("altitudes", {}).get("TN", "—"), res.get("altitudes", {}).get("Projet", "—"),
                       plage(b.get("TN", {}).get("est")), plage(b.get("TN", {}).get("nord")),
                       plage(b.get("TN", {}).get("alt_sans")), plage(b.get("TN", {}).get("alt_avec")),
                       plage(b.get("Projet", {}).get("est")), plage(b.get("Projet", {}).get("nord")),
                       plage(b.get("Projet", {}).get("alt_sans")), plage(b.get("Projet", {}).get("alt_avec")),
                       round(deb, 2), round(rem, 2), foisonnement, tassement,
                       round(deb_f, 2), round(rem_t, 2), round(balance, 2),
                       round(surface_calcul) if surface_calcul is not None else "—"],
        }
    )
    # Rapport + les 4 tables de points (tous les points), séparées par une ligne vide
    sections = [rapport.to_csv(index=False, sep=";")]
    for titre, dfp in res.get("points", {}).items():
        sections.append("\n" + titre + "\n"
                        + dfp.to_csv(index=False, sep=";", float_format="%.3f"))
    st.download_button(
        "📥 Télécharger le rapport (CSV)",
        "".join(sections).encode("utf-8-sig"),
        file_name="rapport_cubature.csv",
        mime="text/csv",
    )

    if pret:
        with st.expander("Aperçu des données importées"):
            t1, t2 = st.tabs(["Terrain naturel", "Terrain projeté"])
            t1.dataframe(df_tn.head(50), use_container_width=True)
            t2.dataframe(df_proj.head(50), use_container_width=True)
