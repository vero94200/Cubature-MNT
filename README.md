# 🏗️ Cubature MNT

Calcul de cubatures (déblais / remblais) entre deux modèles numériques de terrain, par TIN ou grille — application web Streamlit, en français.

**🚀 Application en ligne** : [cubature-mnt.streamlit.app](https://cubature-mnt-ywqyaueuwtjfzc8jtto92z.streamlit.app/)

![Aperçu de l'application](captures/apercu.png)

## Import des données

- **CSV / TXT / KML** 
- **Déplacement des points** : translation globale dX/dY/dZ appliquée à tous les points d'un fichier

## Systèmes de coordonnées

- Détection automatique WGS84 lon/lat vs mètres, ou choix manuel

- **Vérification avant calcul** : liens Google Maps / Plans / Google Earth sur la position supposée de chaque fichier

## Altitudes IGN

Si un fichier WGS84 est sans altitude, l'application les récupère auprès du service altimétrique de l'IGN, au choix :

- **LiDAR HD – sans interpolation** (défaut) : mesure la plus proche
- **LiDAR HD – avec interpolation** : valeur interpolée
- **RGE ALTI (MNT 1 m)** : MNT de référence

Requêtes par paquets de 100 points (limite service : 5/s) ; points hors couverture signalés.

## Calcul et résultats

- **TIN** (précis) ou **grille** (rapide, pas de 0,5 à 5 m)
- **Épaisseur de couche** : ajout (+) ou retranchement (−) aux altitudes du TN et/ou du projet (ex. décapage de terre végétale)
- Foisonnement, tassement, coût de transport
- Déblais, remblais, balance (« Volume à évacuer » / « Volume à apporter »)
- **Carte interactive** déblais/remblais
- **Rapport CSV** : paramètres, modes d'altitudes, emprises, altitudes avec/sans épaisseur, et les 4 tables de points complètes

## Formats

text
Est;Nord;Altitude            → mètres (projeté)
651234,50;6861234,25;102,35

lon;lat;alt                  → WGS84 en degrés (ou lat;lon;alt à cocher)
2,352200;48,856600;35,20

KML : WGS84 lon, lat, altitude (0 si absente → récupération IGN possible).

## Déploiement : [Streamlit Community Cloud](https://share.streamlit.io/) depuis ce dépôt (point d'entrée `app.py`).

## Licence

[MIT](LICENSE) — réutilisation libre, y compris commerciale, en conservant la mention de copyright.
