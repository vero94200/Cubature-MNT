"""Lecture des points (Est, Nord, Altitude) de fichiers DXF et LandXML."""
import io
import xml.etree.ElementTree as ET

import pandas as pd

COLONNES = ["Est", "Nord", "Altitude"]


def _tag(el):
    return el.tag.split("}")[-1]


def surfaces_landxml(contenu: bytes) -> dict:
    """{nom de la surface: liste de (Est, Nord, Altitude)}."""
    try:
        racine = ET.fromstring(contenu)
    except ET.ParseError as e:
        raise ValueError(f"Fichier LandXML invalide : {e}")
    surfaces = {}
    for surf in (el for el in racine.iter() if _tag(el) == "Surface"):
        pts, utiles = {}, set()
        for el in surf.iter():
            if _tag(el) == "P" and el.text:
                v = el.text.split()
                if len(v) >= 3:  # ordre LandXML : Nord Est Z
                    pts[el.get("id")] = (float(v[1]), float(v[0]), float(v[2]))
            elif _tag(el) == "F" and el.text and el.get("i") != "1":
                utiles.update(el.text.split())
        choisis = [p for k, p in pts.items() if not utiles or k in utiles]
        if choisis:
            surfaces[surf.get("name") or f"Surface {len(surfaces) + 1}"] = choisis
    if not surfaces:
        raise ValueError("Aucune surface avec des points dans ce LandXML.")
    return surfaces


def calques_dxf(contenu: bytes) -> dict:
    """{nom du calque: liste de (Est, Nord, Altitude)}."""
    import ezdxf
    from ezdxf import recover

    try:
        doc, _ = recover.read(io.BytesIO(contenu))
    except (IOError, ezdxf.DXFError) as e:
        raise ValueError(f"Fichier DXF invalide : {e}")
    calques = {}
    for e in doc.modelspace():
        t = e.dxftype()
        if t == "POINT":
            pts = [e.dxf.location]
        elif t == "INSERT":
            pts = [e.dxf.insert]
        elif t == "LINE":
            pts = [e.dxf.start, e.dxf.end]
        elif t == "3DFACE":
            pts = [e.dxf.vtx0, e.dxf.vtx1, e.dxf.vtx2, e.dxf.vtx3]
        elif t == "LWPOLYLINE":
            pts = list(e.vertices_in_wcs())
        elif t == "POLYLINE":
            # les enregistrements de faces d'un maillage n'ont pas de position
            pts = [v.dxf.location for v in e.vertices
                   if not (e.is_poly_face_mesh and v.is_face_record)]
            if e.is_2d_polyline:
                z = e.dxf.elevation.z
                pts = [(p.x, p.y, z) for p in (e.ocs().to_wcs(p) for p in pts)]
        else:
            continue
        calques.setdefault(e.dxf.layer, []).extend((p[0], p[1], p[2]) for p in pts)
    if not calques:
        raise ValueError("Aucune entité exploitable (points, lignes, polylignes, faces) dans ce DXF.")
    return calques
