# filtre_pollution.py : traitement quotidien des données brutes EEA

> **Note de mise à jour** — Ce document conserve les explications et simulations de la version initiale Jedha (France et Suisse, GitHub Actions, fenêtre de sept jours). Pour les commandes et règles réellement en production, consulter [le périmètre France](france.md) et [l'automatisation Cloud Run](cloud_run.md). Le mode quotidien rattrape désormais les dates absentes, sans fenêtre glissante ni suppression de la table, et le pipeline est planifié le lundi à 6 h (Paris).

> **Version France** — Voir le [guide actuel](france.md) pour les commandes, les sources et les règles de mise à jour. Ce document décrit la version franco-suisse initiale et ses résultats historiques.


> Ce document décrit l'état du script au 26 novembre 2026.
> En cas de doute, c'est le code de `filtre_pollution.py` qui fait foi.

---

## 1. Rôle du script dans le pipeline

```
API EEA (+ météo) ──► S3 : data/raw/        fichiers bruts horaires, intacts (déposés par le script de capture)
                          │
                          ▼
                 filtre_pollution.py         contrôles, nettoyage, moyennes journalières
                          │
                          ▼
                 Neon (PostgreSQL)           données propres, agrégées par jour
                          │
                ┌─────────┴─────────┐
                ▼                   ▼
           prédiction          dashboard
```

- **Entrée** : un fichier parquet par capteur (France et Suisse, NO2 et O3), lu sur S3 : mesures horaires vérifiées de 2013 à 2025 (jeu EEA E1a) et mesures de l'année en cours (jeu E2a, aussi appelé « UTD », non vérifiées).
- **Sortie** : **une seule table** dans Neon (PostgreSQL), une ligne par station, par polluant et par date. Les jours sont des jours UTC, comme ceux de la météo. Pour chaque jour : la moyenne journalière et, pour l'O3, le maximum journalier de la moyenne glissante sur 8 heures (section 4.4).
- **État au 27/11** : le script est complet, de la lecture sur S3 jusqu'à l'écriture dans Neon (sections 4.1 à 4.9). Depuis le 27/11, il est rangé dans `src/`, à côté de `s3_utils.py` (branche `dev` de l'équipe fusionnée). Depuis le 27/11 au soir, il calcule les jours en UTC, la table Neon a 6 colonnes dont le maximum sur 8 heures de l'O3, et la connexion à Neon passe par `src/db_utils.py` (sections 4.4, 4.5 et 4.8). Il **n'a pas encore tourné** sur S3 ni sur Neon : premier test à faire sur une table Neon de test (section 9). Les lancements de la section 5 ont été faits avec l'ancienne version, qui lisait des fichiers locaux.

---

## 2. Notice d'utilisation

### 2.1 Lancer le script

Depuis la racine du dépôt `projet-demoday`, dans un environnement Python où sont installées les dépendances du projet (`requirements.txt`) :

```
python src/filtre_pollution.py
```

Le script est rangé dans `src/`, à côté de `s3_utils.py` dont il importe les fonctions S3. Il se lance toujours depuis la racine du dépôt, comme les scripts d'extraction de l'équipe (`docs/extraction.md`).

Accès nécessaires, lus dans un fichier `.env` à la racine (jamais poussé sur GitHub) ou, sur GitHub Actions, dans les secrets du dépôt :
- `DATABASE_URL` : adresse de connexion à Neon ;
- `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, `AWS_DEFAULT_REGION` et `S3_BUCKET` : accès au bucket, lus par `connecter_s3()` (`src/s3_utils.py`).

Le modèle du fichier est `.env.example` ; la liste complète des variables du projet est dans `docs/extraction.md`.

Durée du calcul constatée en local : environ 20 secondes pour les 711 fichiers de l'année en cours. Avec la lecture sur S3, il faut ajouter le temps de lecture des fichiers (à mesurer).

Le fichier est découpé en cellules `# %%` : dans VS Code, chaque bloc peut aussi être lancé seul avec **Run Cell** (fenêtre Interactive).

### 2.2 Les deux modes : `complet` et `quotidien`

Le mode se choisit avec le réglage `MODE`, en haut du fichier (section 10.2).

| | `complet` | `quotidien` |
|---|---|---|
| **À quoi il sert** | remplir Neon une première fois avec tout l'historique et l'année en cours | tenir Neon à jour chaque matin |
| **Quand** | une seule fois, à la mise en service (puis seulement en cas de besoin, voir 2.4) | chaque matin à 5 h UTC (`quotidien.yml`, section 6.4) |
| **Qui le lance** | un membre de l'équipe, à la main, en local | le robot GitHub Actions |
| **Données lues sur S3** | E1a (vérifiées, 2013-2025) + E2a (année en cours) | E2a seulement |
| **Ce qui part dans Neon** | toutes les journées, du 01/01/2013 à la veille, après avoir vidé la table | les 7 derniers jours complets (environ 4 700 lignes) : les dates de la fenêtre sont supprimées puis réinsérées (sections 4.6 et 4.8) |
| **Capteurs inactifs** | vérifiés pour E2a seulement (sinon tous les capteurs fermés depuis 2013 seraient signalés) | vérifiés |
| **Durée** | plusieurs minutes (à mesurer) | environ 20 secondes de calcul, plus la lecture sur S3 (à mesurer) |

Les deux modes appliquent exactement les mêmes règles de nettoyage (contrôles, validité, bornes, 18 heures) : les données d'entraînement et celles de production sont donc traitées de la même façon.

### 2.3 Premier lancement : mise en service, étape par étape

**Avant de commencer, vérifier :**
- les fichiers E1a et E2a sont bien sur S3 (déposés par le script de capture) ;
- le `.env` contient `DATABASE_URL` (Neon) et les accès S3 lus par `connecter_s3` (jamais poussé sur GitHub) ;
- le test d'écriture sur une table de test a été fait (section 4.8) ;
- le nom de la table (`TABLE_NEON`) est validé en équipe. Le script crée la table s'il ne la trouve pas (section 4.8) ;
- les bornes et les noms de colonnes sont validés en équipe : ils s'appliquent à tout l'historique, il vaut mieux ne pas avoir à tout recharger.

**Ensuite, dans l'ordre :**

1. **Passer en mode complet** : `MODE = "complet"` dans les réglages.
2. **Lancer en local** : `python src/filtre_pollution.py`.
3. **Lire le bilan** : aucun `ERROR`, nombre de fichiers lus et écartés pour E1a et E2a, période envoyée du 01/01/2013 à la veille, environ 3,8 millions de lignes.
4. **Contrôler dans Neon** :
   ```sql
   SELECT COUNT(*), MIN(date), MAX(date) FROM mesures_journalieres;
   SELECT pg_size_pretty(pg_total_relation_size('mesures_journalieres'));
   ```
   Attendu : environ 3,8 millions de lignes, du 2013-01-01 à la veille, environ 470 Mo (estimation, section 10.4).
5. **Remettre `MODE = "quotidien"`** avant tout commit. Le robot exécute le fichier tel qu'il est sur la branche : un `"complet"` oublié lui ferait relire tout l'historique chaque matin.
6. **Activer le robot** (`quotidien.yml`) **dans les 7 jours** qui suivent le chargement complet. Sinon, les jours entre les deux ne seront jamais envoyés.
7. **Le lendemain matin**, lire le premier bilan quotidien : 7 jours envoyés, environ 4 700 lignes, pas d'`ERROR`.

Il n'est pas nécessaire d'avoir les fichiers E2a les plus frais au moment du chargement complet : si S3 a quelques jours de retard, le premier passage quotidien comble le trou grâce à la fenêtre de 7 jours.

### 2.4 Cas particuliers

| Situation | Que faire |
|---|---|
| Le robot n'a pas tourné pendant 7 jours ou moins | rien : le passage suivant rattrape les jours manqués |
| Le robot n'a pas tourné pendant plus de 7 jours | relancer une fois en quotidien avec `JOURS_A_RECALCULER` plus grand (par exemple 30), puis remettre 7 |
| Une règle de nettoyage change (bornes, 18 heures, codes de validité) | relancer en mode complet : tout est recalculé depuis les fichiers bruts, restés intacts sur S3 |
| L'EEA republie des données de plus de 7 jours | non repris automatiquement ; relancer en mode complet si c'est important |

Choix retenu le 26/11 : en mode complet, le script vide la table (`TRUNCATE`) puis la remplit, dans la même transaction (section 4.8).

---

## 3. Réglages (en haut du fichier)

| Constante | Valeur | Unité | Rôle |
|---|---|---|---|
| `MODE` | `"quotidien"` | | `"complet"` (une seule fois : E1a + E2a) ou `"quotidien"` (chaque matin : E2a), section 2.2 |
| `JEUX` | chemins S3 | | dossiers S3 de chaque jeu (E1a, E2a), section 10.1 |
| `JEUX_PAR_MODE` | `{"complet": ["E1a", "E2a"], "quotidien": ["E2a"]}` | | jeux lus selon le mode |
| `POLLUANTS` | `{8: "NO2", 7: "O3"}` | | codes EEA → noms |
| `CODES_VALIDES` | `[1, 2, 3, 4]` | | codes `Validity` gardés. **Le code 4 porte toutes les mesures valides d'O3 en 2026** |
| `HEURES_MIN` | `18` | heures | un jour n'est gardé que s'il a au moins 18 heures valides |
| `HEURES_MIN_8H` | `6` | heures | O3 : une moyenne glissante sur 8 heures n'est calculée que si au moins 6 des 8 heures sont valides (section 4.4) |
| `MOYENNES_8H_MIN` | `18` | moyennes | O3 : le maximum sur 8 heures d'un jour n'est gardé que si au moins 18 des 24 moyennes sur 8 heures sont valides (section 4.4) |
| `BORNES` | `{8: (-2, 500), 7: (-3, 500)}` | µg/m³ | bornes de plausibilité (minimum, maximum) par code de polluant, appliquées aux heures. Borne haute fondée sur les normes, **borne basse provisoire, choix d'équipe** (section 7.4) |
| `JOURS_A_RECALCULER` | `7` | jours | fenêtre glissante recalculée chaque matin (détail en section 4.6). **À confirmer** avec l'équipe, avec le contenu de Neon |
| `DECALAGE_EEA` | `pd.Timedelta(hours=1)` | heure | décalage des horodatages EEA (UTC+1), retiré dès la lecture pour travailler en UTC comme la météo (section 4.5) |
| `SEUIL_INACTIF_H` | `48` | heures | au-delà, un capteur sans heure valide est signalé inactif |
| `MAX_CAPTEURS_INACTIFS` | `100` | capteurs | au-delà, le bilan lève une erreur (problème probable de pipeline ou d'EEA) |
| `COLONNES_UTILES` | 8 colonnes | | colonnes indispensables, vérifiées dans chaque fichier |
| `TABLE_NEON` | `"mesures_journalieres"` | | nom de la table dans Neon. **Provisoire**, à valider en équipe ; `"mesures_journalieres_test"` pour les tests |

Bornes retenues le 26/11 (justification en section 7.4) :

```python
BORNES = {  # µg/m³ (minimum, maximum) par code de polluant
    # NO2 : max = limite certifiée EN 14211
    # min = -2 : seules 0,01 % des heures 2026 sont sous -1,8, arrondi à l'entier inférieur
    8: (-2, 500),
    # O3 : max = limite certifiée EN 14625
    # min = -3 : seules 0,01 % des heures 2026 sont sous -2,7, arrondi à l'entier inférieur
    7: (-3, 500),
}
```

La borne haute (500) est la limite de la plage certifiée des appareils. La borne basse est un **choix d'équipe provisoire**, fondé sur nos propres données européennes : seules 0,01 % des heures valides 2026 descendent sous -1,8 µg/m³ pour le NO2, et sous -2,7 µg/m³ pour l'O3. Ces valeurs sont arrondies à l'entier inférieur, ce qui donne -2 et -3. Historique du choix : -10, puis -5, puis -4, puis ce critère (section 7.4).

Le logger est configuré dans le même bloc : `HH:MM:SS | NIVEAU | message`.

Supprimés le 26/11 : `DOSSIER_BRUT` (lecture locale, remplacée par S3) et `FICHIER_SORTIE` (sortie locale, remplacée par Neon).

---

## 4. Déroulé du traitement

### 4.1 Lecture sur S3 : `lister_fichiers(s3, bucket)` et `lire_parquet_s3(s3, bucket, cle)`

- **Connexion** : `connecter_s3()` de `src/s3_utils.py` (fichier commun de l'équipe) renvoie le client `s3` et le nom du `bucket`.
- **`lister_fichiers`** choisit les jeux selon le mode (`JEUX_PAR_MODE[MODE]`), parcourt leurs dossiers (`JEUX[jeu]`) avec `lister_cles`, ne garde que les fichiers `.parquet` et renvoie des paires (jeu, clé S3). Chaque fichier garde ainsi son jeu d'origine, qui sert à limiter le contrôle des capteurs inactifs à E2a et à nommer le fichier dans les avertissements.
- **`lire_parquet_s3`** lit un fichier **directement en mémoire** (`io.BytesIO`), sans rien écrire sur le disque. C'est adapté à GitHub Actions, qui démarre chaque matin sur une machine vide.
- Le script ne fait que **lire** sur S3 : aucune écriture ni suppression dans `data/raw/`.
- Chaque lancement relit tous les fichiers du mode choisi. Pour les tests, préférer le mode quotidien, et ne lancer le mode complet qu'une fois.

### 4.2 Contrôles d'un fichier : `controler_fichier(df)`

Un seul contrôle en échec suffit à **écarter le fichier entier**. La fonction lève une `ValueError` ; c'est la boucle principale qui l'écrit dans le log et passe au fichier suivant.

| Contrôle | Règle |
|---|---|
| Colonnes | toutes les `COLONNES_UTILES` sont présentes |
| Fichier vide | au moins une ligne |
| Unité | `Unit` = `ug.m-3` partout |
| Pas de temps | `AggType` = `hour` partout |
| Dates | `Start` et `End` sont bien de type date. Sans ce contrôle, un fichier aux dates en texte ferait planter le calcul de durée (`AttributeError`, non attrapée) et arrêterait tout le traitement au lieu d'écarter ce seul fichier. **Choix du 26/11 : pas de conversion automatique** des dates en texte, car une date mal lue (jour/mois, fuseau) décalerait toutes les heures du fichier sans aucun message. Si le cas apparaît, la conversion se fera dans une étape à part, avec un format imposé et un `WARNING` |
| Durée | `End − Start` = 3 600 secondes pour chaque ligne |
| Doublons | aucune heure de début (`Start`) en double |
| Polluant | un seul code par fichier, présent dans `POLLUANTS` |

### 4.3 Nettoyage des heures : `nettoyer_heures(df, maintenant)`

Renvoie le tableau nettoyé **et** un dictionnaire de compteurs (nombre d'heures retirées par chaque règle). L'ordre des étapes compte : les bornes s'appliquent **sur les heures, avant la moyenne**, d'où l'usage du code du polluant (7 ou 8) et non de son nom.

1. **Validité** : seules les heures dont `Validity` est dans `CODES_VALIDES` sont gardées. Ce filtre retire aussi deux sortes de lignes sans mesure :
   - les valeurs `-999`, le code EEA pour « pas de mesure » ;
   - les **lignes réservées à l'avance** dans les fichiers français : 291 d'entre eux contiennent déjà des lignes pour les heures à venir de la journée (jusqu'à minuit), remplies avec `-999` et `Validity = -1` en attendant la vraie mesure (section 6.2).
2. **Valeur numérique** : `Value` (Decimal) convertie en nombre ; une valeur illisible est retirée.
3. **Bornes de plausibilité** : une heure en dessous du minimum ou au-dessus du maximum de `BORNES[code]` est retirée. Deux compteurs sont calculés juste avant le retrait : `hors_bornes` (toutes les heures retirées, en dessous ou au-dessus) et `au_dessus_borne_haute` (seulement celles au-dessus de 500, qui déclenchent l'alerte du bilan, section 4.7) :
   ```python
   bas, haut = BORNES[code]
   hors_bornes = (df["Value"] < bas) | (df["Value"] > haut)
   compteurs["hors_bornes"] = int(hors_bornes.sum())
   compteurs["au_dessus_borne_haute"] = int((df["Value"] > haut).sum())
   df = df[~hors_bornes]
   ```
   Les compteurs doivent rester **avant** `df = df[~hors_bornes]` : après, les valeurs retirées n'existent plus et le compteur vaudrait toujours 0.
4. **Heures non terminées** : une heure dont la fin (`End`) est postérieure à `maintenant` est retirée.
5. **Compteur** des valeurs négatives gardées : négatives, mais au-dessus du minimum (par exemple -1,5 pour le NO2). Elles restent dans les moyennes (section 7.4).

`maintenant` est calculé une seule fois, au démarrage, en UTC :

```python
maintenant = pd.Timestamp.now(tz="UTC").tz_localize(None)
```

Depuis le 27/11, tout le script travaille en UTC : les horodatages EEA (UTC+1) sont ramenés en UTC dès la lecture (section 4.5). Le résultat ne dépend donc pas de l'ordinateur (GitHub Actions tourne en UTC, un PC en Suisse ou en France à l'heure locale). `tz_localize(None)` retire seulement l'étiquette de fuseau, pour pouvoir comparer `maintenant` aux colonnes `Start` et `End`, qui n'en ont pas.

### 4.4 Moyennes journalières et maximum sur 8 heures : `agreger_date(df)` et `max_moyenne_8h(df)`

1. `date` = date de `Start`, arrondie au jour (`dt.floor("D")`). `Start` ayant été ramené en UTC à la lecture (section 4.5), un jour va de 00:00 à 24:00 UTC, comme la météo ERA5. C'est un horodatage à minuit, converti en vraie date au moment de l'envoi vers Neon.
2. Moyenne (`moyenne`) et nombre d'heures (`nb_heures`) par capteur, polluant et date.
3. Seuls les jours avec au moins 18 heures valides sont gardés (`nb_heures >= HEURES_MIN`). Cela écarte les jours trop incomplets, par exemple à cause d'une maintenance ou d'une panne de plus de 6 heures. La journée en cours est généralement écartée aussi, puisqu'à 5 h UTC elle n'a que quelques heures. Mais un lancement en soirée peut lui en donner 18 : c'est pourquoi la fenêtre (section 4.6) et le mode complet (section 4.9) excluent explicitement le jour en cours.
4. Colonnes ajoutées : `code_pays`, `station_code` (clé de jointure avec la table des stations EEA), `polluant`.
5. Pour l'O3 seulement : `max_moyenne_glissante_8h`, le maximum journalier de la moyenne glissante sur 8 heures (détail ci-dessous). Vide (`NULL`) pour le NO2.

Colonnes de sortie : `samplingpoint`, `station_code`, `code_pays`, `polluant`, `date`, `moyenne`, `max_moyenne_glissante_8h`, `nb_heures`. `samplingpoint` et `nb_heures` servent au calcul, mais ne partent pas dans Neon (section 4.8).

Noms choisis le 26/11 : `date` (au lieu de `jour` ou `Daily`) ; le 27/11 : `code_pays` (au lieu de `pays` ou `Country`). La fonction s'appelait auparavant `agreger_jours`. L'ancien parquet historique (`Country`, `Daily`) n'a pas besoin d'être renommé : le mode complet le remplace.

**Maximum journalier de la moyenne glissante sur 8 heures (O3)** (ajouté le 27/11)

Pour l'ozone, l'indicateur de référence pour la santé n'est pas la moyenne du jour, mais le **maximum journalier de la moyenne glissante sur 8 heures** : c'est sur lui que portent les seuils de l'OMS pour l'O3. La moyenne du jour écrase les pics de l'après-midi, puisque l'ozone redescend la nuit. On garde les deux : la moyenne journalière, utile comme variable pour le modèle, et ce maximum, pour comparer aux seuils.

Règles de calcul (directive 2008/50/CE, annexe VII) :
- moyennes sur 8 heures calculées à partir des heures, mises à jour chaque heure ;
- chaque moyenne est rattachée au jour où elle se termine : la première d'un jour va de 17 h la veille à 1 h, la dernière de 16 h à 24 h ;
- une moyenne sur 8 heures n'est valide qu'avec au moins 6 heures (`HEURES_MIN_8H`) ;
- le maximum d'un jour n'est valide qu'avec au moins 18 moyennes sur 8 heures (`MOYENNES_8H_MIN`).

```python
def max_moyenne_8h(df):
    # Une ligne par heure, y compris les heures manquantes (vides)
    heures = df.set_index("Start")["Value"].sort_index().asfreq("h")
    moyennes_8h = heures.rolling(8, min_periods=HEURES_MIN_8H).mean()
    par_jour = moyennes_8h.groupby(moyennes_8h.index.floor("D")).agg(["max", "count"])
    return par_jour.loc[par_jour["count"] >= MOYENNES_8H_MIN, "max"]
```

- `asfreq("h")` ajoute les heures manquantes comme cases vides : 8 lignes font toujours 8 heures.
- `rolling(8, min_periods=HEURES_MIN_8H)` calcule la moyenne des 8 dernières heures, seulement si au moins 6 sont valides. Elle est rangée sur la dernière heure de la période, donc au jour où la période se termine.
- Le regroupement par jour (`floor("D")`) donne le maximum du jour ; `count` compte les moyennes valides.

Dans `agreger_date`, le calcul n'est fait que pour les fichiers d'O3. La valeur est rattachée aux jours qui ont déjà une moyenne journalière valide (18 heures) : un jour sans moyenne valide n'a pas de ligne. Un jour d'O3 peut avoir une moyenne valide et un maximum non valide : la case est alors vide (`NULL`), comme pour toutes les lignes NO2. Dans Neon, une case vide se teste avec `IS NULL` (jamais `= NULL`), et elle est ignorée par `AVG` et `COUNT(colonne)`.

Testé le 27/11 sur les 3 capteurs O3 locaux, toute l'année 2026 : résultats identiques à une vérification indépendante qui calcule chaque période de 8 heures une par une. 5 jours d'O3 sur 937 n'ont pas de maximum valide.

**Seuils de santé : ceux de l'OMS** (choix du projet, 27/11). Le projet compare ses valeurs aux niveaux recommandés par l'OMS en 2021, et non aux normes européennes :

| Polluant | Indicateur | Niveau OMS 2021 |
|---|---|---|
| O3 | maximum journalier de la moyenne sur 8 heures (`max_moyenne_glissante_8h`) | 100 µg/m³, à ne pas dépasser plus de 3 à 4 jours par an (99e percentile) |
| O3 | saison de pointe : moyenne de ce maximum sur les 6 mois consécutifs les plus élevés | 60 µg/m³ |
| NO2 | moyenne sur 24 heures (`moyenne`) | 25 µg/m³, à ne pas dépasser plus de 3 à 4 jours par an (99e percentile) |
| NO2 | moyenne annuelle | 10 µg/m³ |

Le calcul du maximum sur 8 heures suit la définition de la directive européenne ; l'OMS exprime aussi son niveau pour l'O3 sur ce maximum journalier. Seuls les seuils retenus sont ceux de l'OMS. Le script ne fait que calculer les valeurs : la comparaison aux seuils se fera dans le dashboard et dans l'évaluation du modèle.

### 4.5 Tous les fichiers : `traiter_fichiers(s3, bucket, fichiers, maintenant)`

Pour chaque paire (jeu, clé S3) : lecture sur S3 et contrôle (erreurs attendues : `ValueError`, `OSError`, et `ClientError` de boto3 pour un fichier introuvable ou inaccessible ; toute autre erreur arrête le script volontairement, pour ne pas masquer un bug), nettoyage, addition des compteurs, détection d'inactivité **seulement pour E2a** (sinon tous les capteurs fermés depuis 2013 seraient signalés), agrégation. Renvoie **une seule table** journalière (E1a et E2a réunis), les totaux et la liste des capteurs inactifs.

**Passage en UTC** (ajouté le 27/11) : juste après le contrôle, `DECALAGE_EEA` (1 heure) est retiré de `Start` et de `End`. Les heures EEA, en UTC+1, deviennent des heures UTC, et toute la suite (fenêtre, capteurs inactifs, jours) travaille en UTC, comme la météo (section 11.1). Le passage se fait **avant** le filtre de la fenêtre, pour que la fenêtre soit coupée sur une heure UTC.

```python
brut["Start"] = brut["Start"] - DECALAGE_EEA
brut["End"] = brut["End"] - DECALAGE_EEA
```

**En mode quotidien, filtre dès la lecture** (ajouté le 26/11) : juste après le contrôle du fichier, on ne garde que les heures à partir du début de la fenêtre de 7 jours, **plus 7 heures avant** (ajout du 27/11 : la première moyenne sur 8 heures d'un jour commence à 17 h la veille, section 4.4). Les contrôles (doublons, durée…) restent faits sur le fichier entier, avant le filtre.

```python
if MODE == "quotidien":
    debut = maintenant.normalize() - pd.Timedelta(
        days=JOURS_A_RECALCULER, hours=7
    )
    brut = brut[brut["Start"] >= debut]
    if brut.empty:  # aucune heure récente : capteur inactif
        inactifs.append((nom, None))  # aucune heure dans la fenêtre
        continue
```

- **Pourquoi** : chaque fichier EEA contient toute l'année. Sans ce filtre, les compteurs du bilan portaient sur toute l'année, et une valeur anormale de mars était recomptée chaque matin. Avec le filtre, le bilan décrit exactement ce qui est envoyé.
- **Le `if brut.empty`** est indispensable : un capteur arrêté depuis plus de 7 jours n'a plus aucune heure après le filtre. Sans cette clause de garde, `nettoyer_heures` planterait sur ce fichier vide et arrêterait tout le traitement. Le capteur est noté inactif, et on passe au suivant.
- **Les 7 heures en plus** : sans elles, le premier jour de la fenêtre n'aurait pas les heures de la veille au soir. Testé le 27/11 : son maximum sur 8 heures sortait vide pour CH0002R et CH0003R, et faux pour FR01011 (78,9 au lieu de 79,6 µg/m³). Ces 7 heures ne créent pas de ligne en trop : elles forment un jour de 7 heures, écarté par la règle des 18 heures puis par la fenêtre. Elles entrent seulement dans les compteurs du bilan.
- En mode complet, rien n'est filtré : chaque fichier est lu en entier, et les heures de la veille sont déjà là (limites au passage de 2025 à 2026 : section 11.1).

**Capteurs inactifs** (E2a seulement) : chaque capteur inactif est noté sous forme de paire (nom du fichier, nombre d'heures sans donnée valide). La valeur `None` veut dire « aucune heure valide dans la fenêtre », c'est-à-dire un capteur arrêté depuis plus de 7 jours. Le bilan s'en sert pour distinguer les nouvelles pannes des anciennes (section 4.7).

```python
if jeu == "E2a":
    derniere = propre["Start"].max()
    if pd.isna(derniere):
        inactifs.append((nom, None))
    else:
        ecart_h = (maintenant - derniere).total_seconds() / 3600
        if ecart_h > SEUIL_INACTIF_H:
            inactifs.append((nom, ecart_h))
```

### 4.6 Fenêtre glissante de 7 jours : `garder_derniers_jours(journalier, maintenant)`

Chaque matin, le script ne se contente pas d'envoyer la veille. Il recalcule les `JOURS_A_RECALCULER` derniers jours complets (7 aujourd'hui), **sans le jour en cours**, et ces lignes **remplaceront** dans Neon celles qui existent déjà pour la même station, le même polluant et le même jour. Si aucun fichier n'a pu être traité, la fonction renvoie un tableau vide. En mode complet, cette fenêtre ne s'applique pas : `main()` garde toutes les dates, sauf le jour en cours.

**Exemple : lancement du 27/11 à 5 h UTC**

| Étape | Valeur |
|---|---|
| `maintenant` | 27/11, 05:00 |
| `aujourdhui = maintenant.normalize()` | 27/11, 00:00 |
| `debut = aujourdhui - 7 jours` | 20/11, 00:00 |
| Jours envoyés (`debut <= date < aujourdhui`) | du 20/11 au 26/11, soit 7 jours |
| Jour exclu | le 27/11, commencé depuis 5 heures seulement |

Le lendemain, la fenêtre avance d'un jour (du 21/11 au 27/11). Chaque jour est donc recalculé 7 matins de suite avant de ne plus bouger.

**Pourquoi recalculer plusieurs jours**

1. **Les réseaux de mesure reviennent sur leurs données pendant environ 24 heures.** Les fichiers de l'année en cours (UTD) sont des données non vérifiées, renvoyées en continu : chaque heure est republiée pendant environ 24 h (`ResultTime` donne la dernière publication, section 6.3). Pendant ce délai, une valeur peut être corrigée, ou une heure peut passer d'invalide à valide (ou l'inverse). Une moyenne calculée la veille peut donc changer le lendemain. La règle européenne prévoit ces corrections : après un contrôle qualité supplémentaire, la version mise à jour remplace l'originale ([décision 2011/850/UE, article 10](https://data.public.lu/en/datasets/6704cff6e96a9ab28bfaebd2/)).
2. **Certaines heures arrivent en retard.** Le retard médian est de 2,3 h en Suisse et de 3,4 h en France, et environ 5 % des capteurs français dépassent 6 h (section 6.4). Un jour qui n'avait pas ses 18 heures valides au premier passage peut les atteindre au suivant : il entre alors dans Neon.
3. **Le rattrapage après une panne.** Si le traitement ne tourne pas un matin (robot GitHub Actions en panne, EEA indisponible, erreur), le passage suivant recalcule automatiquement les jours manqués, dans la limite de la fenêtre.

**Pourquoi 7 jours et pas 2 : une marge volontaire**

La révision par l'EEA dure environ 24 h : en théorie, recalculer la veille et l'avant-veille suffirait. Nous avons volontairement pris une marge bien plus large, pour être sûrs de ne rien manquer :

- les 24 h sont un **constat** fait sur nos téléchargements, pas un engagement écrit de l'EEA. Des republications en paquet existent (287 heures de Payerne republiées le 1er juillet, section 6.3) ;
- une semaine couvre une panne de plusieurs jours (un week-end prolongé, par exemple) sans aucune intervention ;
- le coût supplémentaire est presque nul : les fichiers bruts contiennent déjà toute l'année et le script calcule de toute façon toutes les moyennes avant de garder la fenêtre. Seules quelques milliers de lignes sont écrites (4 036 pour 6 jours lors du premier lancement).

**Limites**

- **Panne de plus de 7 jours** : les jours plus anciens ne sont pas rattrapés. Il faut alors relancer une fois avec une valeur plus grande (par exemple `JOURS_A_RECALCULER = 30`), ou faire un chargement complet de l'année.
- **Republication de données anciennes** (plus de 7 jours) : elle n'est pas reprise. Si cela devient un problème, un rechargement complet périodique de l'année est possible.
- La valeur de 7 reste **à confirmer avec l'équipe**, en même temps que le contenu de Neon.

### 4.7 Bilan : `ecrire_bilan(totaux, inactifs, fenetre)`

| Niveau | Contenu |
|---|---|
| `INFO` | fichiers lus et écartés, heures retirées par règle, négatives gardées, période envoyée, liste des capteurs toujours inactifs |
| `WARNING` | heures au-dessus de la borne haute (500), capteurs devenus inactifs depuis hier (48 à 72 heures sans donnée) |
| `ERROR` | plus de `MAX_CAPTEURS_INACTIFS` capteurs inactifs, ou aucune ligne à envoyer |

Quand il n'y a aucune ligne à envoyer, l'`ERROR` donne la raison :
- tous les fichiers ont été écartés (`fichiers_lus == fichiers_ecartes`) : les avertissements « Fichier écarté » donnent le détail ;
- en quotidien : aucun jour avec 18 heures valides dans les 7 derniers jours, ce qui oriente vers des fichiers S3 pas à jour (capture en panne) ;
- en complet : aucun jour avec au moins 18 heures valides.

**Alerte sur les bornes (corrigée le 26/11)** : avant, les compteurs portaient sur toute l'année, et le `WARNING` « hors bornes » se serait affiché tous les matins (318 heures au 26/11, dont le 574,7 de mars). Une alerte qui sonne chaque jour finit par ne plus être lue. Deux changements :
- en mode quotidien, les compteurs ne portent plus que sur la fenêtre de 7 jours (filtre dès la lecture, section 4.5) ;
- le `WARNING` ne regarde plus que la **borne haute** : une valeur au-dessus de 500 est rare (une seule heure sur toute l'année 2026) et mérite un coup d'œil (panne de capteur ou vrai épisode exceptionnel). Les heures sous la borne basse, qui sont du bruit de mesure normal (environ 6 par fenêtre de 7 jours), restent comptées en `INFO`.

```python
if totaux.get("au_dessus_borne_haute", 0) > 0:
    logger.warning(
        f"{totaux['au_dessus_borne_haute']} heure(s) au-dessus de la borne haute : "
        "valeurs à vérifier"
    )
```

Une même valeur au-dessus de 500 déclenche l'alerte tant qu'elle reste dans la fenêtre, soit 7 matins au plus. Dans tous les cas, ces heures sont retirées : l'alerte ne fait que prévenir.

**Alerte sur les capteurs inactifs (corrigée le 26/11)** : avant, le `WARNING` listait chaque matin tous les capteurs inactifs, dont environ 27 stations fermées depuis des semaines ou des mois. On n'aurait plus remarqué un capteur qui vient réellement de tomber en panne. Le script ne garde aucune mémoire d'un jour à l'autre, mais l'ancienneté suffit :
- un capteur sans donnée depuis **48 à 72 heures** vient de passer le seuil depuis le lancement d'hier : c'est une **nouvelle** panne, signalée en `WARNING`, une seule fois ;
- au-delà de 72 heures (ou sans aucune heure valide dans la fenêtre), il était déjà signalé la veille : il est listé en `INFO`.

```python
nouveaux = [
    nom
    for nom, ecart_h in inactifs
    if ecart_h is not None and ecart_h <= SEUIL_INACTIF_H + 24
]
anciens = [nom for nom, _ in inactifs if nom not in nouveaux]
if nouveaux:
    logger.warning(
        f"{len(nouveaux)} capteur(s) devenu(s) inactif(s) depuis hier : "
        + ", ".join(nouveaux)
    )
if anciens:
    logger.info(
        f"{len(anciens)} capteurs toujours inactifs : " + ", ".join(anciens)
    )
```

Le contrôle `MAX_CAPTEURS_INACTIFS` compte toujours l'ensemble des capteurs inactifs, nouveaux et anciens. Limite : si le robot ne tourne pas un jour, un capteur tombé en panne pendant ce trou peut dépasser directement les 72 heures ; il apparaît alors en `INFO`, sans `WARNING`.

### 4.8 Envoi vers Neon : `connecter_db()` et `envoyer_vers_neon(moteur, a_envoyer, maintenant)`

**Connexion** : par `connecter_db()`, la fonction commune de `src/db_utils.py`, écrite par Nicolas (même rôle que `s3_utils.py` pour S3). L'adresse est lue dans `DATABASE_URL` (fichier `.env` en local, secret GitHub en production), et le préfixe `postgresql://` est remplacé par `postgresql+psycopg://` pour utiliser le pilote psycopg 3. Si la variable manque, le script s'arrête avec un message explicite. Jusqu'au 27/11, le script avait sa propre copie de cette fonction, `connecter_neon()`, identique : elle a été supprimée, pour que tous les scripts se connectent de la même façon.

**Table** : créée par le script si elle n'existe pas (`CREATE TABLE IF NOT EXISTS`).

| Colonne | Type SQL | Contenu |
|---|---|---|
| `station_code` | `TEXT` | code de la station, clé de jointure avec la table des stations |
| `code_pays` | `TEXT` | `FR` ou `CH` |
| `polluant` | `TEXT` | `NO2` ou `O3` |
| `date` | `DATE` | jour de la moyenne, en UTC (de 00:00 à 24:00 UTC, comme la météo) |
| `moyenne` | `DOUBLE PRECISION` | moyenne journalière en µg/m³ |
| `max_moyenne_glissante_8h` | `DOUBLE PRECISION`, vide possible | O3 : maximum journalier de la moyenne glissante sur 8 heures, en µg/m³ (section 4.4). `NULL` pour le NO2 et pour les jours d'O3 sans maximum valide |

Clé primaire : `(station_code, polluant, date)`.

**Colonnes retirées le 27/11**, à la demande de l'équipe, pour gagner de la place (section 10.4) : `samplingpoint` (identifiant EEA du capteur), `nb_heures` (nombre d'heures valides du jour, de 18 à 24) et `dataset` (`E1a` vérifié ou `E2a` non vérifié). Le script calcule toujours `samplingpoint` et `nb_heures` quand il en a besoin, mais ne les envoie plus. Ce qu'on perd :
- `dataset` : aujourd'hui, la date suffit (jusqu'en 2025 : vérifié ; 2026 : non vérifié) ;
- `nb_heures` : on sait seulement que chaque jour compte au moins 18 heures valides ;
- `samplingpoint` : une ligne désigne une station et un polluant, plus un capteur. Dans tout l'historique (1 169 couples station-polluant) comme dans la fenêtre 2026, chaque couple n'a qu'un seul capteur : rien ne se mélange.

**Sécurité anti-doublons** : si une station avait un jour deux capteurs pour le même polluant (capteur remplacé ou doublé), la clé primaire refuserait la deuxième ligne, toute la transaction serait annulée et Neon ne recevrait rien ce jour-là. Avant l'envoi, le script fait donc la moyenne des capteurs concernés, pour les deux colonnes de valeurs, et le signale en `WARNING` :

```python
cle = ["station_code", "code_pays", "polluant", "date"]
doublons = lignes.duplicated(cle)
if doublons.any():
    logger.warning(
        f"{doublons.sum()} doublons station-polluant-jour : moyenne des capteurs"
    )
    lignes = lignes.groupby(cle, as_index=False)[
        ["moyenne", "max_moyenne_glissante_8h"]
    ].mean()
```

Testé le 27/11 sur la fenêtre 2026 locale : sans doublon, aucune ligne ne change ; avec un doublon ajouté exprès, les deux lignes sont fusionnées et la clé reste unique.

**Envoi**, en une seule transaction :

| Mode | Avant l'insertion | Insertion |
|---|---|---|
| `quotidien` | suppression des dates de la fenêtre (`date >= début AND date < aujourd'hui`) | les 7 jours recalculés |
| `complet` | `TRUNCATE` : la table est vidée | toutes les lignes, par paquets de 5 000 |
| autre valeur | rien : erreur `MODE inconnu`, Neon annule tout | rien |

**Protections**
- **Tout ou rien** : la suppression et l'insertion ne sont validées ensemble qu'à la fin. Si l'insertion échoue, Neon annule aussi la suppression et la table revient à son état d'avant. Les lignes « lignes de la fenêtre supprimées » du log sont écrites avant cette validation : c'est la dernière ligne, « lignes écrites », qui confirme que tout est passé.
- **Suppression limitée à la fenêtre**, avec les mêmes bornes que `garder_derniers_jours` : l'historique n'est jamais touché en quotidien. Toute la fenêtre est supprimée, pas seulement les jours renvoyés : un jour qui tombe sous 18 heures après une correction de l'EEA disparaît donc aussi de Neon, ce qui est voulu.
- **Rien à envoyer, rien de supprimé** : si la sélection est vide, la fonction s'arrête avant de toucher la table. Sans ce garde-fou, une fenêtre vide effacerait 7 jours sans rien remettre.
- **Pas de doublons** : la clé primaire les interdit, et la sécurité anti-doublons fusionne avant l'envoi les rares cas de deux capteurs sur une même station.
- **Dates passées en paramètres** (`:debut`, `:fin`), jamais collées dans le texte SQL. Le nom de la table, lui, vient des réglages.
- **Vider la table n'est jamais le cas par défaut** : le `TRUNCATE` ne s'exécute que si `MODE` vaut exactement `"complet"` (`elif MODE == "complet":`). Toute autre valeur lève une erreur, et la transaction est annulée. Sans ce `elif`, une faute de frappe ou un futur troisième mode viderait toute la table.

**Test avant la mise en service**
1. Mettre `TABLE_NEON = "mesures_journalieres_test"` et lancer en mode quotidien.
2. Dans l'éditeur SQL de Neon : `SELECT COUNT(*), MIN(date), MAX(date) FROM mesures_journalieres_test;`. Attendu : environ 4 700 lignes sur 7 dates.
3. Relancer une deuxième fois : le script doit supprimer autant de lignes qu'il en réécrit, et `COUNT(*)` ne doit pas bouger. C'est la preuve qu'il n'y a pas de doublons.
4. Supprimer la table de test (`DROP TABLE mesures_journalieres_test;`) et remettre le vrai nom dans `TABLE_NEON`.

Une table créée avant le 27/11, avec les anciennes colonnes, doit d'abord être supprimée : `CREATE TABLE IF NOT EXISTS` ne modifie pas une table qui existe déjà.

### 4.9 Lancement : `main()`

1. Heure de référence (`maintenant`, UTC), puis contrôle de `MODE` : une valeur autre que `complet` ou `quotidien` arrête le script tout de suite, avec un message clair, avant de lire le moindre fichier.
2. Connexion à S3 et liste des fichiers selon le mode. Le log affiche le nombre de fichiers par jeu ; s'il n'y en a aucun, `ERROR` et arrêt.
3. Traitement de tous les fichiers : une seule table pour tous les jeux.
4. Sélection de ce qu'on envoie : la fenêtre de 7 jours en quotidien, toutes les dates sauf le jour en cours en complet (sans ce filtre, un lancement en soirée pourrait garder un jour incomplet qui a déjà atteint 18 heures).
5. Bilan.
6. Connexion à Neon (`connecter_db`) et envoi.

Protégé par `if __name__ == "__main__":` : importer une fonction depuis un notebook ne lance pas le traitement.

---

## 5. Lancements de contrôle sur les fichiers locaux

Mêmes fichiers pour tous les lancements : 711 fichiers E2a téléchargés le 25/11/2026 vers 11 h 20.

| Indicateur | 1er lancement (26/11, 16 h 09) | 2e lancement (26/11, 19 h 07) | 3e lancement (26/11, 19 h 17) |
|---|---|---|---|
| Version du script | ancienne borne (`BORNE_MAX = {7: 400}`), sans contrôle des dates | `BORNES` à -5 / 500, contrôle des dates | `BORNES` à -2 (NO2) et -3 (O3) |
| Fichiers lus / écartés | 711 / 0 | 711 / 0 | 711 / 0 |
| Heures invalides retirées | 161 479 | 161 479 | 161 479 |
| Heures hors bornes | 3 (O3 > 400) | 2 : le 574,7 d'O3 et **une seule** heure de NO2 sous -5 | **318** : le 574,7 d'O3 et **317 heures** sous la borne basse |
| Heures futures / illisibles | 0 / 0 | 0 / 0 | 0 / 0 |
| Valeurs négatives gardées | 14 142 | 14 141 | 13 825 (14 142 - 317) |
| Capteurs inactifs (> 48 h) | 34 (27 réels + 7 dus à l'âge des fichiers locaux) | 34, les mêmes | 34, les mêmes |
| Fenêtre envoyée | 4 036 lignes, du 19 au 24/11 | 4 036 lignes, du 19 au 24/11 | 4 036 lignes, du 19 au 24/11 |
| Durée | environ 20 s | environ 21 s | environ 22 s |

Lecture du 2e lancement : passer de -10 à -5 n'a retiré qu'**une heure sur toute l'année 2026**, sans changer la fenêtre. Le 25/11 manque dans la fenêtre parce que les fichiers locaux s'arrêtent le 25/11 vers 11 h (moins de 18 heures ce jour-là) ; en production, avec des fichiers frais chaque matin, la fenêtre couvrira 7 jours complets.

Lecture du 3e lancement : la borne basse -2 / -3 retire **317 heures** sur toute l'année 2026, contre 1 à -5. C'est cohérent avec le critère : par construction, moins de 0,01 % des heures valides de chaque polluant sont sous la borne. Aucun des 7 jours de la fenêtre n'est perdu (4 036 lignes, comme avant). Les compteurs sont cohérents entre eux : 318 = 1 + 317, et 13 825 = 14 142 - 317.

---

## 6. Constats de l'exploration des données 2026 (justification des règles)

### 6.1 Format
- Mêmes 12 colonnes et mêmes types que l'historique validé (E1a).
- `Verification` = 3 (non vérifié) partout ; l'historique n'a que des 1.
- Valeurs à 4 décimales (contre 1 dans l'historique, arrondi par les experts).
- `AggType` = `hour` pour les 711 fichiers ; aucun doublon.
- Codes de validité : 395 fichiers avec `-1, 1`, 316 fichiers avec `-1, 4` (O3). Aucun -99, 2 ou 3.

### 6.2 Valeurs spéciales
- `-999` avec `Validity = -1` : code « pas de mesure », en Suisse comme en France.
- **Cases réservées françaises** : 291 fichiers français contiennent des lignes pour les heures à venir (jusqu'à minuit), avec `-999` et `Validity = -1`. Le filtre de validité les retire.
- Négatives valides : présentes dans 253 fichiers, minimum -8,58 µg/m³ (bruit de mesure près de zéro).

### 6.3 Republication des données
- `ResultTime` est la date de la **dernière** publication d'une heure, pas de la première : chaque heure est renvoyée pendant environ 24 h (fenêtre glissante), puis parfois republiée en paquet (ex. 287 heures de Payerne republiées le 1er juillet).
- Conséquences : `ResultTime` n'est pas utilisé ; le script recalcule chaque matin une fenêtre de plusieurs jours, et l'écriture dans Neon devra **remplacer** les lignes existantes (clé capteur + jour).

### 6.4 Délai de disponibilité
Retard mesuré entre le début de la dernière heure valide et le téléchargement :

| | Suisse | France |
|---|---|---|
| Retard médian | 2,3 h | 3,4 h |
| Capteurs à jour sous 3 h | 93,5 % | 0,9 % |
| sous 4 h | 96,8 % | 84,7 % |
| **sous 6 h** | **96,8 %** | **94,8 %** |
| sous 24 h | 96,8 % | 95,2 % |

Plateau atteint à 6 h. Avec des jours UTC, la dernière heure de la veille commence à 23:00 UTC : un lancement à 5 h UTC arrive 6 heures plus tard et dispose donc de toute la veille. Les capteurs manquants au-delà sont les capteurs inactifs.

### 6.5 Capteurs inactifs
27 capteurs sans heure valide depuis plus de 48 h au moment du téléchargement (2 en Suisse, 25 en France), dont des **stations entières** (NO2 et O3 arrêtés le même jour : FR37038, FR35005, FR31008…). Le plus ancien s'est arrêté le 5 janvier.

### 6.6 Exemple Payerne (CH0002R, NO2)
7 877 heures, 417 invalides (5,3 %, contre 0,5 % dans l'historique), réparties sur toute l'année (13 à 77 par mois, davantage en été), 6 heures absentes en octobre. 307 jours gardés du 1er janvier au 24 novembre.

---

## 7. Bornes de plausibilité : données et références

### 7.1 Distribution des heures valides (711 fichiers)

| | O3 (7) | NO2 (8) |
|---|---|---|
| minimum | -3,8 | -8,58 |
| quantile 0,01 % (seules 0,01 % des heures sont en dessous) | -2,7 | -1,8 |
| médiane | 61,9 | 8,6 |
| quantile 99,9 % | 162,8 | 87,8 |
| quantile 99,99 % | 188,0 | 114,1 |
| maximum | 574,7 | 369,8 |

### 7.2 Pics suspects et effet de la règle des 18 heures

| Capteur | Polluant | Date, heure | Valeur | Heures valides ce jour | Effet sans borne |
|---|---|---|---|---|---|
| FR40006_7 | O3 | 18/03, 12 h-13 h | 574,7 ; 410,5 | 2 | jour déjà écarté |
| FR39016_7 | O3 | 31/10, 18 h | 483,9 | 13 | jour déjà écarté |
| FR10041_7 | O3 | 23/10, 11 h-12 h | 398,6 ; 294,2 | 23 | entre dans la moyenne |
| CH0004R | NO2 | 26/08, 15 h | 369,8 | 22 | entre dans la moyenne |
| FR39016_7 | O3 | 11/11, 22 h-23 h | 318,2 ; 315,0 | 24 | entre dans la moyenne |
| FR01016_8 | NO2 | 25/10, 5 h et 7 h | 289,3 ; 217,4 | 23 | entre dans la moyenne |
| FR39016_7 | O3 | 13/11, 19 h | 263,7 | 20 | entre dans la moyenne |

- Les O3 élevés en automne et la nuit sont chimiquement improbables (l'ozone se forme sous un soleil fort).
- FR01016 (25/10) montre une montée et une descente progressives (1,9 → 79 → 289 → [invalide] → 217 → 81 → 35) : profil d'un **épisode local réel** plutôt que d'une erreur.
- FR40006 (18/03) : 2 heures valides entourées d'heures invalides, signature probable d'une maintenance ou d'un étalonnage.

### 7.3 Références officielles

| Référence | Contenu | Usage proposé |
|---|---|---|
| Norme EN 14211 (NO2, chimiluminescence) | plage de certification jusqu'à 500 µg/m³ | borne haute NO2 = 500 |
| Norme EN 14625 (O3, photométrie UV) | plage de certification de 0 à 500 µg/m³ | borne haute O3 = 500 |
| EEA, codes de validité | code 2 : valide, sous la limite de détection (valeur mesurée donnée) ; code 3 : valide, sous la limite de détection, remplacée par 0,5 × la limite | aucune borne basse ; codes absents des fichiers 2026 (section 6.1) |
| Directive (UE) 2024/2881, annexe I, section 4 | NO2 : information 150, alerte 200 (3 h consécutives) ; O3 : information 180, alerte 240 | **pas une borne** : ce sont des niveaux réels, qu'on veut prévoir |
| JRC, outil de détection d'anomalies spatio-temporelles | comparaison d'une mesure à ses voisines (temps, espace) | piste d'amélioration pour les pics plausibles pour l'appareil mais improbables dans leur contexte |

Avec des bornes à 500, une seule heure serait retirée (le 574,7, sur un jour déjà écarté) : les pics suspects restants seraient documentés comme **limite connue** des données non vérifiées.

### 7.4 Borne basse : ce que disent les références

**Aucun texte européen ne fixe de borne basse.**
- La directive 2024/2881 ne fixe que des plafonds (valeurs limites, seuils d'information et d'alerte).
- Les normes EN 14211 et EN 14625 définissent une plage de certification qui part de 0, mais elles contrôlent aussi la dérive du zéro des appareils. De petites valeurs négatives sont donc un comportement normal de l'instrument près de zéro, pas une panne.
- L'EEA ne fixe pas de borne non plus. Elle prévoit des codes de validité pour les valeurs sous la limite de détection (codes 2 et 3), mais aucun fichier 2026 ne les utilise : les valeurs négatives portent les codes 1 ou 4.

**Pourquoi -2 et -3.** Aucun texte officiel européen ne fixe de valeur minimale : la directive et les normes ne fixent que des plafonds. Il fallait pourtant une limite pour écarter les valeurs négatives aberrantes. Nous avons donc choisi des valeurs par défaut, tirées de nos propres données : seules 0,01 % des heures 2026 descendent sous -1,8 µg/m³ pour le NO2 et sous -2,7 µg/m³ pour l'O3, ce qui donne -2 et -3 une fois arrondi à l'entier inférieur. C'est un choix d'équipe, transparent et vérifiable, à revoir si une référence officielle apparaît.

Les valeurs négatives au-dessus de ce minimum sont gardées : ce sont les petites erreurs normales des appareils autour de zéro. Les remplacer par zéro tirerait toutes les moyennes vers le haut.

**Critère retenu : nos propres données européennes.** On prend la valeur sous laquelle se trouvent seulement 0,01 % des heures valides 2026 (le « quantile 0,01 % », section 7.1), puis on l'arrondit à l'entier inférieur :

| Polluant | Seules 0,01 % des heures 2026 sont sous | Minimum observé | Borne basse retenue |
|---|---|---|---|
| NO2 | -1,8 | -8,58 | **-2** |
| O3 | -2,7 | -3,8 | **-3** |

Formulation pour la présentation : « la borne basse ne retire que les valeurs extrêmes : seules 0,01 % des heures mesurées en 2026 descendent plus bas ». C'est un choix d'équipe, mais transparent et vérifiable.

**Historique des options testées**

| Option | NO2 | O3 | Statut | Heures 2026 retirées |
|---|---|---|---|---|
| Départ | -10 | -10 | valeur initiale provisoire | aucune (minimums : NO2 -8,58, O3 -3,8) |
| Stricte | -5 | -5 | choix d'équipe | **1** heure de NO2 (2e lancement, section 5) |
| Intermédiaire | -4 | -4 | choix d'équipe, abandonné avant test | non mesuré |
| **Retenue** | **-2** | **-3** | choix d'équipe, fondé sur les 0,01 % d'heures les plus basses | **317** heures (3e lancement), moins de 0,01 % des heures valides |

Limites de ce critère :
- les quantiles viennent des données 2026 non vérifiées (E2a) ; ils peuvent être différents sur l'historique vérifié (E1a, valeurs à 1 décimale). À recalculer lors du chargement complet ;
- la borne est tirée des données qu'elle filtre : c'est acceptable pour couper une queue extrême, mais il faut le dire.

Points d'attention quand la borne basse devient plus stricte :
- on ne retire que des valeurs basses, jamais de hautes : les moyennes journalières sont légèrement tirées vers le haut. C'est aussi pourquoi on ne remplace pas les négatives par zéro ;
- quelques jours peuvent passer sous les 18 heures valides ;
- la même borne doit être appliquée à l'historique avant l'entraînement, sinon le modèle n'est pas entraîné sur les mêmes données que celles qu'il reçoit en production ;
- les heures sous la borne basse sont comptées en `INFO`, sans alerte : sinon le `WARNING` s'afficherait presque tous les matins (section 4.7).

---

## 8. Environnement et outils

- Développé et testé avec Python 3.14 et pandas 3.0.6. Avec pandas 2, les colonnes de texte sortent en `object` au lieu de `str` et des avertissements NumPy apparaissent : utiliser les versions de `requirements.txt`.
- Écriture choisie pour éviter un avertissement de dépréciation : `duree.dt.total_seconds() == 3600`.
- Formatage et vérification : `ruff format src/filtre_pollution.py` puis `ruff check src/filtre_pollution.py` (`All checks passed!` attendu).
- Dépendances du script, à faire figurer dans `requirements.txt` : `pandas`, `pyarrow` (lecture des parquet), `boto3` (S3), `python-dotenv` (fichier `.env`), `sqlalchemy` et `psycopg[binary]` (Neon). Le script importe aussi deux fichiers de l'équipe, dans `src/` : `s3_utils.py` et `db_utils.py`.
- En production, seul `requirements.txt` compte : versions à bloquer (`==`), puis test dans un environnement vide avant de brancher GitHub Actions.

---

## 9. Reste à faire

| Sujet | Dépend de |
|---|---|
| Commit et push de l'indicateur 8 heures, de `connecter_db` et de la doc (deuxième commit du 27/11 ; le premier est dans la PR #10) | — |
| Noms de la table et des colonnes : en anglais comme `cities` et `weather_daily`, ou en français (question posée à l'équipe le 27/11) | équipe |
| Type `REAL` au lieu de `DOUBLE PRECISION` pour les valeurs, comme dans `weather_daily` (environ 20 Mo de gagnés) | équipe |
| Premier test en quotidien sur S3 : environ 711 fichiers E2a, des chiffres proches de la section 5 | commit |
| Test de l'écriture dans Neon sur une table de test, deux lancements de suite (section 4.8) | test S3 |
| Dépendances dans `requirements.txt` (section 8), versions bloquées, version de Python dans `quotidien.yml` | accord de Seb |
| Validation en équipe : nom de la table (`TABLE_NEON`) et borne basse (-2 / -3) | équipe |
| Chargement complet (mode `complet`) : historique + 2026 dans Neon (section 2.3) | tests validés |
| Recalcul des quantiles de la borne basse sur l'historique (section 7.4) | chargement complet |
| Durée de la fenêtre glissante (`JOURS_A_RECALCULER`, section 4.6) | équipe |
| Test dans un environnement vide | étapes précédentes |
| Code de sortie en erreur pour GitHub Actions (`sys.exit(1)` si `ERROR`) | branchement du robot |
| Option de lancement `--complet`, à la place du changement de `MODE` à la main | après les tests |
| Ordre du robot quotidien : `extract_eea.py` (mise à jour des fichiers E2a) **avant** `filtre_pollution.py` (section 11.2) | branchement du robot |
| Contrôle de couverture dans le bilan : stations inconnues ou sans coordonnées, hors des 18 déjà connues (section 11.3) | table `stations` (`docs/stations.md`) |
| Détection des sauts entre heures voisines (piste JRC) | temps disponible |

Faits le 26/11 au soir : réglages `MODE` / `JEUX`, lecture sur S3, colonne `dataset`, renommage `jour` → `date`, raison dans l'`ERROR` « aucune ligne à envoyer », bloc d'écriture dans Neon, filtre de la fenêtre dès la lecture en quotidien, alerte limitée à la borne haute, vidage de la table seulement en mode `complet` explicite, contrôle de `MODE` au lancement, alerte limitée aux capteurs devenus inactifs depuis la veille. Fait le 27/11 : branche `dev` de l'équipe fusionnée (`src/s3_utils.py`, scripts d'extraction, documentation), script déplacé dans `src/` avec `git mv`. Faits le 27/11 au soir : jours en UTC (`DECALAGE_EEA`, `maintenant` en UTC), table Neon réduite à 5 colonnes (`samplingpoint`, `nb_heures` et `dataset` retirés, `pays` renommé `code_pays`, clé `(station_code, polluant, date)`), sécurité anti-doublons avant l'envoi. Faits le 27/11, ensuite : PR #8 fusionnée par Seb, PR #10 ouverte (UTC, 5 colonnes, doc) ; connexion par `connecter_db` de `src/db_utils.py` ; colonne `max_moyenne_glissante_8h` pour l'O3 (section 4.4) ; seuils de santé de l'OMS retenus. Les noms de colonnes sont alignés, et l'historique repassera par les mêmes bornes que 2026, puisque le même script traite les deux jeux.

---

## 10. Lecture sur S3, deux jeux de données, un seul résultat dans Neon (décisions du 26/11)

Décidé le 26/11 avec l'équipe : le même script traite l'historique **et** l'année en cours, pour remplir **une seule** table dans Neon. Les deux jeux ont exactement le même format (mêmes 12 colonnes, mêmes types, vérifié pendant l'exploration), donc les fonctions de nettoyage s'appliquent telles quelles. Avantage : une seule chaîne de traitement, avec les mêmes règles (bornes, négatives, 18 heures) pour les données d'entraînement et celles de production. Elle remplacera le notebook `extraction_historique.ipynb`.

### 10.1 Chemins sur S3 (bucket `air-meteo-jedha-nd`, région eu-west-3)

| Données | Chemins |
|---|---|
| Pollution vérifiée (**E1a**), 2013-2025 | `data/raw/FR/`, `data/raw/CH/` |
| Pollution non vérifiée (**E2a**), année en cours | `data/raw/eea_non_verifiees/FR/`, `data/raw/eea_non_verifiees/CH/` |
| Météo ERA5 | `data/raw/era5/` |
| Métadonnées des stations | `data/raw/metadata/EEA_stations_meta_table.parquet` |

E2a est le nom EEA des données « UTD » explorées en section 6. Description complète dans `docs/extraction.md`. Pas de chevauchement entre les deux jeux : l'historique s'arrête au 31/12/2025, les fichiers 2026 commencent au 1er janvier.

### 10.2 Deux modes de lancement

| Mode | Quand | Données lues | Ce qui part dans Neon |
|---|---|---|---|
| `complet` | une seule fois, à la main, en local | E1a + E2a en entier | toutes les journées |
| `quotidien` | chaque matin à 5 h UTC (GitHub Actions) | E2a uniquement | les 7 derniers jours, en remplacement (section 4.6) |

L'historique est figé : le relire chaque matin ne servirait à rien. Le chargement complet inclut déjà 2026, donc il n'y a pas de trou entre l'historique et le quotidien.

Réglages (en tête de la cellule Réglages) :

```python
MODE = "quotidien"  # "complet" : une seule fois (E1a + E2a) ; "quotidien" : chaque matin (E2a)

# Fichiers bruts sur S3 (bucket air-meteo-jedha-nd), voir docs/extraction.md sur dev
JEUX = {
    "E1a": ["data/raw/FR/", "data/raw/CH/"],  # vérifiées, 2013-2025
    "E2a": ["data/raw/eea_non_verifiees/FR/", "data/raw/eea_non_verifiees/CH/"],  # année en cours
}
JEUX_PAR_MODE = {
    "complet": ["E1a", "E2a"],
    "quotidien": ["E2a"],
}
```

### 10.3 Ce qui a changé dans le script (codé le 26/11, pas encore testé)

- **Lecture** : les fichiers sont lus directement en mémoire depuis S3 avec `src/s3_utils.py` (`connecter_s3`, `lister_cles`), au lieu de `glob` en local. Rien n'est téléchargé sur le disque, ce qui convient à GitHub Actions. Seules les clés en `.parquet` sont gardées.
- **Erreurs** : attraper aussi `ClientError` (boto3), pour qu'un fichier introuvable sur S3 soit écarté au lieu d'arrêter tout le traitement.
- **Colonne `dataset`** (E1a / E2a) : ajoutée le 26/11, retirée le 27/11 à la demande de l'équipe (section 4.8).
- **Capteurs inactifs** : contrôlés seulement pour E2a. Sinon, tous les capteurs fermés depuis 2013 déclencheraient l'`ERROR` « trop de capteurs inactifs ».
- **Fenêtre de 7 jours** : seulement en mode quotidien. En complet, toutes les dates sauf le jour en cours.
- **Sortie** : écriture directe dans Neon (section 4.8), plus de fichier local. `DOSSIER_BRUT` et `FICHIER_SORTIE` sont supprimés.
- Le script ne fait que **lire** sur S3 : il n'écrit jamais dans `data/raw/`.

### 10.4 Points à régler

- Fait le 27/11 : `dev` fusionné dans `feature/filtre-pollution` (`git fetch upstream` puis `git merge upstream/dev`), et script déplacé dans `src/` (`git mv`), à côté de `s3_utils.py`.
- Place dans Neon (offre gratuite : 1 Go de stockage par projet, 5 Go de transfert par mois), estimation à vérifier :

  | Élément | Lignes | Taille estimée |
  |---|---|---|
  | Historique 2013-2025 | 3 590 141 | |
  | 2026 en entier | environ 244 000 (219 029 au 24/11, extrapolé) | |
  | **Total fin 2026** | **environ 3,83 millions** | |
  | Table (6 colonnes, environ 64 octets par ligne en moyenne : 68 pour l'O3, 60 pour le NO2) | | environ 245 Mo |
  | Index de la clé station + polluant + date (environ 31 octets par ligne) | | environ 120 Mo |
  | **Total** | | **environ 365 Mo**, puis environ 23 Mo de plus par an |

  Avant le 27/11, avec 8 colonnes et la clé capteur + date, l'estimation était d'environ 470 Mo : retirer `samplingpoint`, `nb_heures` et `dataset` fait gagner environ 120 Mo, table et index compris. La colonne du maximum sur 8 heures en ajoute environ 15 (8 octets par ligne d'O3, presque rien pour le NO2). Chaque index supplémentaire (par exemple sur `date` pour le dashboard) ajouterait environ 80 à 100 Mo.
- Transfert réseau : 5 Go par mois sur l'offre gratuite, et la base est suspendue jusqu'au mois suivant si la limite est atteinte. Le dashboard doit donc demander des données filtrées ou déjà agrégées, jamais les 3,8 millions de lignes à chaque affichage.
- Plus tard : remplacer le changement de `MODE` à la main par une option au lancement (`python src/filtre_pollution.py --complet`), pour ne pas oublier de remettre `quotidien`.

---

## 11. Lien avec la suite du pipeline

Les jointures avec les stations et la météo, le chargement de la météo dans Neon et la préparation des données du modèle ne font pas partie de ce script. Voir `docs/stations.md` (table des stations), `docs/chargement_meteo.md` (météo) et `docs/schema_bdd.md` (tables et liens). Cette section ne garde que ce qui touche `filtre_pollution.py`.

### 11.1 Définition du jour : UTC, comme la météo (fait le 27/11)

Les horodatages EEA sont en UTC+1 (`docs/dictionnaire_donnees_eea.md`). La météo, elle, est en jours UTC (de 00:00 à 24:00 UTC), et `docs/extraction.md` demande la même définition du jour pour la pollution. Avant le 27/11, le script calculait ses moyennes sur des jours UTC+1 (de 23:00 UTC la veille à 23:00 UTC) : les deux journées étaient décalées d'une heure.

Depuis le 27/11, les horodatages sont ramenés en UTC dès la lecture (`DECALAGE_EEA`, section 4.5) et `maintenant` est en UTC (section 4.3). `agreger_date` n'a pas changé : ses jours sont simplement devenus des jours UTC. Reste à vérifier, comme le signale la documentation de l'équipe, que les réseaux français et suisses déclarent bien le même fuseau.

Conséquences à connaître :
- **Écart possible avec les statistiques officielles.** La directive européenne raisonne en heure d'Europe centrale (UTC+1), l'échelle des horodatages EEA. Nos jours UTC sont décalés d'une heure : nos moyennes et nos maximums sur 8 heures peuvent différer légèrement des chiffres publiés par l'EEA. Pour l'O3, l'effet est minime, puisque le pic tombe l'après-midi. Choix assumé : l'accord avec la météo, en jours UTC, compte davantage.
- **Passage de 2025 à 2026 en mode complet (limite connue).** Les deux années sont dans deux fichiers différents (E1a et E2a), traités séparément. Avec le passage en UTC, la dernière heure du 31/12/2025 (23 h UTC) se trouve dans le fichier E2a : la moyenne de ce jour est calculée sur 23 heures au lieu de 24 (Payerne, O3 : 51,2 au lieu de 50,2 µg/m³). Le maximum sur 8 heures du 01/01/2026 est calculé sans les heures du 31/12 au soir (Payerne : même résultat qu'avec les deux fichiers réunis, 65,2 µg/m³). Un jour par capteur, toujours au-dessus des 18 heures : on laisse ainsi. Corriger demanderait de réunir les fichiers E1a et E2a de chaque capteur avant le calcul.
- **Premier jour de l'historique (01/01/2013).** Il n'a pas de veille : ses 4 premières moyennes sur 8 heures ont moins de 6 heures et sont ignorées, mais il en reste 20, et le jour reste valide.

### 11.2 Ordre du robot quotidien

`src/extract_eea.py` remplace les fichiers E2a à chaque lancement. Dans GitHub Actions, il doit donc tourner **avant** `filtre_pollution.py`, sinon le script traiterait les fichiers de la veille.

### 11.3 Contrôle de couverture dans le bilan (à ajouter)

La table `stations` existe depuis le 27/11 (`docs/stations.md`). Le bilan pourra donc signaler en `WARNING` les capteurs des données du jour dont la station est absente de cette table, ou sans coordonnées : sans coordonnées, pas de météo, et le capteur sortirait du modèle sans que personne ne le remarque.

Les stations déjà connues sans coordonnées seront notées une fois comme « connues », pour n'alerter que sur les nouvelles ; sinon, l'alerte sonnerait tous les matins (même problème que le `WARNING` sur les bornes, section 4.7). Au 27/11, **18 stations** sont connues sans métadonnées, toutes françaises : 15 dans l'historique (FR03044, FR18058, FR21041, FR21042, FR23252, FR25500, FR31057, FR31067, FR31069, FR37041, FR37095, FR41073, FR47157, FR50227, FR50232) et 3 nouvelles en 2026 (FR35031, FR47131, FR50064). FR25500 n'a aucun jour valide après nettoyage : 17 stations ont donc des lignes dans Neon sans coordonnées. Ne pas confondre avec les « 18 points de mesure sur 1 175 » de `docs/extraction.md` : ce sont les capteurs des 15 stations de l'historique, une station pouvant mesurer le NO2 et l'O3. Le fichier des stations étant figé (2015-2023), la liste s'allongera avec chaque nouvelle station : c'est tout l'intérêt de ce contrôle. En attendant, `docs/schema_bdd.md` donne une requête SQL qui liste ces stations. Attention : `docs/stations.md` classe FR25500 parmi les stations de 2026, alors que dans les fichiers locaux du 25/11 elle n'apparaît que dans l'historique vérifié (E1a) : à vérifier sur S3.

---

## Sources

- EN 14211, plage de certification NO2 (version 2012) : https://din.de/en/wdc-beuth:din21:146720023
- EN 14211:2024, qui remplace la version 2012 : https://knowledge.bsigroup.com/products/ambient-air-standard-method-for-the-measurement-of-the-concentration-of-nitrogen-dioxide-and-nitrogen-monoxide-by-chemiluminescence-1
- EN 14625, plage de certification O3 : https://din.de/en/getting-involved/standards-committees/krdl/publications/wdc-beuth:din21:146720212
- Décision 2011/850/UE, article 10 (mise à jour des données « à jour » après contrôle qualité) : https://data.public.lu/en/datasets/6704cff6e96a9ab28bfaebd2/
- EEA, codes de validité des mesures : https://dd.eionet.europa.eu/vocabulary/aq/observationvalidity
- Directive (UE) 2024/2881 : http://data.europa.eu/eli/dir/2024/2881/oj
- Directive 2008/50/CE, annexe VII (maximum journalier de la moyenne sur 8 heures, règles de validité) : https://legislation.gov.uk/eudr/2008/50/annex/VII/data.htm
- OMS, lignes directrices 2021 sur la qualité de l'air (niveaux recommandés) : https://www.ncbi.nlm.nih.gov/books/NBK574591/table/ch3.tab26/
- EEA, état de la qualité de l'air 2026, NO2 (normes UE et niveaux OMS) : https://www.eea.europa.eu/en/analysis/publications/air-quality-status-report-2026/nitrogen-dioxide-no2
- JRC, outil de détection d'anomalies : https://publications.jrc.ec.europa.eu/repository/handle/JRC79215
- Neon, limites de l'offre gratuite : https://neon.com/faqs/free-plan-limits-and-quotas
