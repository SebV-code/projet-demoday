# Mise en service du périmètre France

Le pipeline traite les stations françaises et les 66 villes de [villes.csv](../data/reference/villes.csv).
Les identifiants historiques sont conservés. Ne pas renuméroter le fichier.
Les données suisses déjà présentes restent consultables en SQL. Le modèle Power BI
et l’API filtrent les données françaises. Les modèles prédictifs existants ont
été entraînés sur le périmètre initial et ne sont pas réentraînés par ces scripts.

## Première exécution sur la base existante

Depuis la racine du dépôt, dans l’environnement Python du projet, commencer par les contrôles. La commande de tests s'applique si le dossier local `tests/` est disponible.

```powershell
python -m unittest discover -s tests
python src/check_connexions.py
python src/load_meteo.py --dry-run
```

Le contrôle météo parcourt les CSV sans accéder à Neon. Il ne valide pas les droits SQL.
Les commandes suivantes mettent à jour les données. Le premier lancement crée
la table technique suivi_meteo_s3 dans Neon. Il faut donc pouvoir créer cette table.

```powershell
python src/extract_meteo.py
python src/load_meteo.py
python src/maj_stations.py --dry-run
python src/maj_stations.py
```

Relancer le rattachement des stations une fois est important. Une station frontalière
française pouvait auparavant pointer vers Genève. Elle sera associée à la ville
française la plus proche. La distance enregistrée change donc aussi pour ces stations.
La commande de simulation des stations lit Neon sans y écrire.

Le déclenchement automatique est désormais hebdomadaire via [Cloud Scheduler et Cloud Run](cloud_run.md).
Pour lancer manuellement la mise à jour des mesures de pollution, exécuter
`python src/extract_eea.py` puis, en cas de succès, `python src/filtre_pollution.py`.
Sur une installation vide, lancer également `python src/extract_metadata.py` avant
les stations et utiliser le mode complet pour le premier chargement de pollution.

## Ce qui change

- **Météo** — Pour un mois donné, le CSV de `data/raw/era5_fr/` est prioritaire sur celui de `data/raw/era5/`. Dans les archives mixtes, seules les lignes FR sont lues pour le traitement. Corriger la version prioritaire si les deux existent.
- **Extraction** — Le premier passage vérifie les couples ville/jour et les 24 heures des mois terminés. Le cache S3 `data/raw/era5_fr/mois_valides.json` évite ensuite de télécharger ces fichiers tant que leur ETag reste le même. `python src/extract_meteo.py --rescan` force le contrôle et peut réécrire des CSV incomplets.
- **Chargement** — Au premier passage, Neon renvoie les mesures françaises existantes pour comparaison. Ensuite seuls les mois nouveaux ou modifiés sont comparés. `python src/load_meteo.py --rescan` relit les fichiers et répare les écarts, sans suppression. À utiliser aussi après une modification manuelle des données ou des règles de calcul.
- **Pollution** — Le mode quotidien cherche les dates UTC sans aucune mesure française entre le 1er janvier 2013 et hier inclus. Il lit E2a puis, pour les années antérieures encore absentes, E1a. Si aucune date ne manque, le filtre ne lit aucun Parquet. L’extraction EEA en amont reste indépendante. Une date sans données exploitables sera retentée. Une date partiellement renseignée ou corrigée à la source n’est pas retraitée automatiquement. Le mode complet traite tout l’historique. Dans les deux cas, une mesure absente conserve sa dernière valeur en base. Une invalidation définitive à la source demande donc une vérification manuelle. Au-delà de 100 capteurs inactifs, le chargement est bloqué avant écriture.
- **Power BI** — Rouvrir le projet puis actualiser les quatre tables pour appliquer les filtres à l’import. Les anciennes sélections enregistrées sur des villes suisses peuvent nécessiter une réinitialisation des segments. Redéployer l’API pour servir sa version France.

## Transferts EEA vers S3

Le premier passage d’`extract_eea.py` télécharge et publie les Parquet récents E2a
pour initialiser `data/raw/eea_non_verifiees/FR/suivi_eea.json`. Les fichiers
vérifiés E1a déjà présents restent inchangés.

Ensuite, chaque fichier E2a est vérifié auprès du fournisseur. Si le serveur
répond HTTP 304, aucun contenu Parquet ne transite. Si le serveur livre le
contenu, le script compare son empreinte SHA-256 avant toute écriture S3.
Une copie S3 manquante ou remplacée est réinitialisée. La perte du JSON
entraîne un nouveau passage complet sur E2a. Aucune dépendance supplémentaire.

Le bilan distingue les téléchargements évités, les contenus reçus identiques
et les Parquet publiés. Le gain dépend des réponses du serveur. Le filtre Neon
continue de rattraper seulement les jours absents. Une correction tardive
dans S3 ne modifie donc pas automatiquement une journée déjà présente dans Neon.
