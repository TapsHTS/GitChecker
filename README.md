<div align="center">

# GitChecker

**Surveillance automatique des releases GitHub, téléchargement d'assets et explorateur de fichiers intégré.**

[![Python](https://img.shields.io/badge/Python-3.12%2B-2563EB?style=for-the-badge&logo=python&logoColor=white)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.115%2B-009688?style=for-the-badge&logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![Uvicorn](https://img.shields.io/badge/Uvicorn-ASGI-1E293B?style=for-the-badge)](https://www.uvicorn.org/)
[![License: MIT](https://img.shields.io/badge/Licence-MIT-16A34A?style=for-the-badge)](LICENSE)

</div>

---

**GitChecker** est une interface web légère et sobre permettant de surveiller des dépôts GitHub, de détecter automatiquement les nouvelles releases (stables et/ou pre-releases), d'en télécharger les fichiers dans `saved/<reponame>/<tag>/` et d'envoyer des notifications via webhooks.

## Aperçu

![Interface de GitChecker](docs/preview.png)

---

## Fonctionnalités

- **Surveillance automatique (Cron intégré)** : vérifie périodiquement l'ensemble des dépôts configurés selon un intervalle réglable (par défaut toutes les 15 minutes), avec support des en-têtes `ETag` (`If-None-Match`) pour préserver le quota d'API GitHub.
- **Dépôts surveillés (Onglet 1)** :
  - Ajout rapide par URL (`https://github.com/auteur/depot`) ou identifiant (`auteur/depot`).
  - Prise en charge des **releases stables** et des **pre-releases** (réglage indépendant par dépôt).
  - Téléchargement en streaming des assets de release (et repli optionnel sur l'archive `.zip` du code source) avec sauvegarde de `RELEASE_NOTES.md`.
  - Contrôles par dépôt : vérification manuelle, accès direct aux fichiers, mise en pause et suppression.
- **Explorateur `/saved` (Onglet 2)** :
  - Navigation par dossiers dans `saved/<reponame>/<tag>/`.
  - Aperçu rapide des fichiers texte (`.md`, `.txt`, `.json`, `.log`, `.yml`, `.toml`, `.xml`), téléchargement direct depuis le navigateur et suppression sécurisée.
- **Webhooks de notification sortants** :
  - Déclenchés automatiquement dès qu'une nouvelle release est détectée et téléchargée.
  - Formats supportés : **Discord**, **Slack**, **ntfy**, **JSON brut** ou détection automatique selon l'URL, avec bouton de test intégré.

---

## Installation

### Prérequis

- Python **3.10+** (testé avec Python 3.12)

### Mise en place

```bash
git clone https://github.com/TapsHTS/GitChecker.git
cd GitChecker

python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

---

## Lancement

```bash
source .venv/bin/activate
uvicorn app:app --host 127.0.0.1 --port 8090
```

Ouvrez ensuite `http://127.0.0.1:8090` dans votre navigateur.

### Exécution en arrière-plan (avec PM2)

```bash
pm2 start .venv/bin/python --name gitchecker --cwd "$(pwd)" -- -m uvicorn app:app --host 127.0.0.1 --port 8090
pm2 save
```

---

## Structure du projet

```text
GitChecker/
├── app.py               # Serveur FastAPI, planificateur cron, téléchargeur & webhooks
├── requirements.txt     # Dépendances Python (FastAPI, Uvicorn, HTTPX)
├── static/
│   ├── index.html       # Interface web à 2 onglets
│   ├── styles.css       # Thème sobre bleu / blanc / gris
│   └── app.js           # Logique frontend
├── docs/
│   └── preview.png      # Capture de présentation
├── saved/               # Fichiers téléchargés par dépôt (ignoré par git)
└── data/                # État persistant state.json (ignoré par git)
```

---

## Webhooks supportés

| Service | Format | Comportement |
|---|---|---|
| **Discord** | `discord` (ou `auto`) | Embed structuré avec tag, lien de release et nombre de fichiers |
| **Slack** | `slack` (ou `auto`) | Message formaté avec titre, tag et lien |
| **ntfy** | `ntfy` (ou `auto`) | Notification push avec titre, tag et lien cliquable |
| **Personnalisé** | `json` | Payload JSON complet (`event`, `repo`, `tag`, `name`, `html_url`, `prerelease`, `downloaded_files`) |

---

## Licence

Ce projet est distribué sous licence **MIT** — voir le fichier [LICENSE](LICENSE).
