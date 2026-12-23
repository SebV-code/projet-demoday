# API FastAPI — Prédiction de pollution

Le service `api/api.py` charge au démarrage les deux modèles Joblib stockés dans `models/`. Les modèles historiques ont été entraînés avec France et Suisse ; le formulaire n'accepte plus que FR. Pour les anciens fichiers, la variable `code_pays_CH` attendue est fixée à 0, et les entrées sont toujours contrôlées par rapport à la liste et à l'ordre exacts enregistrés dans le modèle.

## Lancement local

Depuis la racine, avec Python 3.14 :

```powershell
python -m pip install -r api/requirements_api.txt
python -m uvicorn api.api:app --host 127.0.0.1 --port 8000
```

Ou, pour utiliser le Dockerfile racine avec Docker Compose :

```powershell
docker compose up --build
```

Ouvrir [Swagger](http://localhost:8000/docs). Le port 8000 doit être libre. `DATABASE_URL` est nécessaire uniquement pour les routes qui lisent Neon ; utiliser de préférence un compte SQL en lecture seule. La route de formulaire n'a pas besoin d'accéder à Neon.

## Routes

| Méthode | Route | Fonction |
|---|---|---|
| GET | `/health` | Disponibilité des modèles chargés |
| POST | `/predict` | Estimation sur un formulaire de variables météo et station ; corps de formulaire |
| GET | `/villes` | Villes françaises avec station à 20 km ou moins |
| POST | `/predict/ville` | Estimation moyenne à l'échelle d'une ville et d'une date historique ; corps de formulaire |

### Formulaire de prédiction (hors Neon)

Dans Swagger ou en Python :

```python
import requests

url = "http://localhost:8000"
rep = requests.post(url + "/predict", data={"polluant": "NO2"}, timeout=30)
rep.raise_for_status()
print(rep.json())
```

Le formulaire accepte les dix variables météo du jour, les cinq variables météo de la veille, le mois, le jour de semaine (0 = lundi), le type de station, sa zone, le pays (FR) et la pollution de la veille. Le caractère week-end et l'encodage catégoriel sont calculés dans le code. Les plages Pydantic sont celles du domaine de travail retenu et ne représentent pas des limites physiques. Pour O₃, fournir notamment la variable `veille` adaptée au maximum glissant 8 h ; les valeurs préremplies concernent un exemple NO₂ de Metz le 25/11/2025.

La réponse JSON contient `polluant`, `prediction` et `unite` (µg/m³).

### Prédiction par ville (Neon)

```python
villes = requests.get(url + "/villes", timeout=30).json()
print(villes)
rep = requests.post(
    url + "/predict/ville",
    data={"ville_id": 10, "jour": "2025-11-25", "polluant": "NO2"},
    timeout=30,
)
rep.raise_for_status()
print(rep.json())
```

Choisir un identifiant retourné par `/villes` et une date disponible dans la base. La requête récupère la météo du jour et de la veille, la pollution de la veille et les caractéristiques des stations. Les stations à plus de 20 km ou présentant des données absentes/hors plage sont exclues. Les valeurs par défaut de Metz ne servent pas à combler les données manquantes des villes.

La réponse réussie indique notamment la ville, le jour, le polluant, la prédiction moyenne et le nombre de stations utilisées. Si aucune station n'est exploitable, la réponse 404 détaille les exclusions. Voir [machine learning](machine_learning.md) pour les limites : ERA5 historique n'est pas une source de prévisions météo.

## Gestion des erreurs

- 422 : formulaire invalide, pays non autorisé ou valeurs hors plage.
- 404 : ville inconnue ou aucune station exploitable.
- 503 : modèle ou base indisponible.
- 500 : erreur de prédiction ou incompatibilité des variables.

Les identifiants SQL ne sont jamais renvoyés dans les messages d'erreur.

## Déploiement

Le Dockerfile racine cible Python 3.14 et n'installe que les dépendances de `api/requirements_api.txt`. Il embarque les fichiers .joblib ; le Dockerfile de l'ETL sous `deploy/` est indépendant. Pour Render, utiliser ce Dockerfile ou le service Python configuré avec une version complète compatible, une commande d'installation `pip install -r api/requirements_api.txt` et l'exécution Uvicorn sur le port attribué. Configurer `DATABASE_URL` comme secret du service ; ne pas l'inscrire dans le code.

Les nouveaux artefacts ML nécessitent une nouvelle validation de compatibilité et le redéploiement de l'API. Une mise à jour Cloud Run de l'ETL ne met pas à jour l'API.

Test local des modèles (si le dossier tests est disponible) : `python -m unittest discover -s tests -p test_api.py`.
