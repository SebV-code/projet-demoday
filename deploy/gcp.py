"""Déployer depuis le poste de travail avec Python, gcloud et le .env existant."""
import argparse
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import requests
from dotenv import dotenv_values

RACINE = Path(__file__).resolve().parents[1]
PROJET = "demoday-air-meteo"
REGION = "europe-west1"
DEPOT = "demoday-pipeline"
JOB = "pollution-meteo"
SCRIPTS = ["pipeline", "config", "db_utils", "s3_utils",
           "extract_eea", "filtre_pollution", "extract_meteo", "load_meteo"]
SECRETS = {"DATABASE_URL": "demoday-neon-direct",
           "AWS_ACCESS_KEY_ID": "demoday-aws-id",
           "AWS_SECRET_ACCESS_KEY": "demoday-aws-secret"}


def gc(*args, entree=None, afficher=False):
    """Toujours indiquer le projet. Ne jamais afficher un secret ou un jeton."""
    cli = shutil.which("gcloud.cmd") or shutil.which("gcloud")
    if not cli:
        raise RuntimeError("Installer Google Cloud CLI puis lancer gcloud auth login")
    resultat = subprocess.run([cli, *args, "--project="+PROJET, "--quiet"],
                              input=entree, stdout=None if afficher else subprocess.PIPE)
    if resultat.returncode:
        raise RuntimeError("Échec de gcloud " + " ".join(args[:3]))
    return (resultat.stdout or b"").decode("utf-8").strip()


def prevol():
    compte = gc("auth", "list", "--filter=status:ACTIVE", "--format=value(account)")
    if not compte or compte.endswith("gserviceaccount.com") or "@" not in compte:
        raise RuntimeError("Lancer gcloud auth login avec ton compte Google personnel.")
    if gc("projects", "describe", PROJET, "--format=value(projectId)") != PROJET:
        raise RuntimeError("Projet inaccessible")
    if gc("billing", "projects", "describe", PROJET, "--format=value(billingEnabled)").lower() != "true":
        raise RuntimeError("Activer la facturation sur " + PROJET)
    print("Projet vérifié", PROJET, "Région", REGION, "Alertes", compte)
    return compte


def contexte(destination):
    """Liste explicite des fichiers envoyés à Cloud Build. Aucun .env ni dossier Git."""
    for fichier in ["data/reference/villes.csv", "sql/historique_actualisations.sql",
                    *[f"src/{nom}.py" for nom in SCRIPTS]]:
        cible = destination / fichier
        cible.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(RACINE / fichier, cible)
    for nom in ["Dockerfile", "requirements.txt"]:
        shutil.copyfile(RACINE / "deploy" / nom, destination / nom)


def compte_service(nom):
    adresse = f"{nom}@{PROJET}.iam.gserviceaccount.com"
    if adresse not in gc("iam", "service-accounts", "list", "--format=value(email)").splitlines():
        gc("iam", "service-accounts", "create", nom)
    return adresse


def lier_secret(nom, adresse):
    gc("secrets", "add-iam-policy-binding", nom, "--member=serviceAccount:"+adresse,
       "--role=roles/secretmanager.secretAccessor", "--condition=None")


def secrets(env, execution, rotation):
    existants = gc("secrets", "list", "--format=value(name.basename())").splitlines()
    for variable, nom in SECRETS.items():
        if nom not in existants:
            gc("secrets", "create", nom, "--replication-policy=automatic")
        # Lire depuis stdin pour ne jamais exposer la valeur dans la commande.
        versions = gc("secrets", "versions", "list", nom, "--filter=state=ENABLED",
                      "--format=value(name)", "--limit=1")
        if rotation or not versions:
            gc("secrets", "versions", "add", nom, "--data-file=-", entree=env[variable].encode())
        lier_secret(nom, execution)


def construire():
    depots = gc("artifacts", "repositories", "list", "--location="+REGION,
                "--format=value(name.basename())").splitlines()
    if DEPOT not in depots:
        gc("artifacts", "repositories", "create", DEPOT, "--location="+REGION,
           "--repository-format=docker")
    image = f"{REGION}-docker.pkg.dev/{PROJET}/{DEPOT}/pipeline:v{int(time.time())}"
    with tempfile.TemporaryDirectory() as dossier:
        contexte(Path(dossier))
        gc("builds", "submit", dossier, "--region="+REGION, "--tag="+image,
           "--default-buckets-behavior=regional-user-owned-bucket", afficher=True)
    return image


def deployer_job(nom, image, identite, horloge, env):
    options = ["--region="+REGION, "--image="+image, "--service-account="+identite,
               "--tasks=1", "--parallelism=1", "--max-retries=0", "--cpu=1"]
    # Le seul job planifié exécute le pipeline complet.
    variables = f"GEE_PROJECT={PROJET},S3_BUCKET={env['S3_BUCKET']},AWS_DEFAULT_REGION={env['AWS_DEFAULT_REGION']}"
    references = ",".join(f"{k}={v}:latest" for k, v in SECRETS.items())
    options += ["--memory=2Gi", "--task-timeout=5400s", "--set-env-vars="+variables,
                "--set-secrets="+references]
    gc("run", "jobs", "deploy", nom, *options, afficher=True)
    gc("run", "jobs", "add-iam-policy-binding", nom, "--region="+REGION,
       "--member=serviceAccount:"+horloge, "--role=roles/run.invoker")


def planifier(nom, horaire, horloge):
    existants = gc("scheduler", "jobs", "list", "--location="+REGION,
                   "--format=value(name.basename())").splitlines()
    verbe = "update" if nom in existants else "create"
    uri = f"https://run.googleapis.com/v2/projects/{PROJET}/locations/{REGION}/jobs/{nom}:run"
    gc("scheduler", "jobs", verbe, "http", nom, "--location="+REGION,
       "--schedule="+horaire, "--time-zone=Europe/Paris", "--uri="+uri,
       "--http-method=POST", "--oauth-service-account-email="+horloge,
       "--max-retry-attempts=3", "--min-backoff=120s", "--max-backoff=600s")
    etat = gc("scheduler", "jobs", "describe", nom, "--location="+REGION, "--format=value(state)")
    if etat != "ENABLED":
        raise RuntimeError(f"Vérifier le planificateur {nom} ({etat}) dans la console")
    print(nom, horaire, "Europe/Paris", etat)


def alertes(email):
    """Réutiliser le canal du compte actif. Une politique couvre le déclenchement et le job."""
    jeton = gc("auth", "print-access-token")
    session = requests.Session()
    session.headers["Authorization"] = "Bearer " + jeton
    session.headers["x-goog-user-project"] = PROJET
    base = f"https://monitoring.googleapis.com/v3/projects/{PROJET}/"

    def api(methode, chemin, donnees=None):
        rep = session.request(methode, base+chemin, json=donnees, timeout=40)
        if not rep.ok:
            raise RuntimeError(f"Cloud Monitoring {rep.status_code} : {rep.json()['error']['message']}")
        return rep.json()

    canaux = api("GET", "notificationChannels").get("notificationChannels", [])
    canal = next((c for c in canaux if c["type"] == "email"
                  and c["labels"].get("email_address") == email and c.get("enabled", True)), None)
    if canal is None:
        canal = api("POST", "notificationChannels", {"type": "email", "displayName": "DemoDay",
                    "labels": {"email_address": email}})
    titre = "DemoDay - échec ou données à vérifier"
    # Déclenchement HTTP en erreur OU erreur/avertissement du traitement.
    filtre = (f'(resource.type="cloud_run_job" AND resource.labels.location="{REGION}" '
              f'AND resource.labels.job_name="{JOB}" '
              'AND (severity>=ERROR OR (severity=WARNING AND jsonPayload.message="Bilan"))) '
              f'OR (resource.type="cloud_scheduler_job" AND resource.labels.location="{REGION}" '
              f'AND resource.labels.job_id="{JOB}" AND severity>=ERROR)')
    politique = {"displayName": titre, "combiner": "OR", "enabled": True,
                 "conditions": [{"displayName": "Incident du pipeline",
                                 "conditionMatchedLog": {"filter": filtre}}],
                 "alertStrategy": {"notificationRateLimit": {"period": "3600s"}, "autoClose": "86400s"},
                 "notificationChannels": [canal["name"]]}
    regles = api("GET", "alertPolicies").get("alertPolicies", [])
    for regle in regles:
        if regle["displayName"] == titre:
            politique["name"] = regle["name"]
            api("PATCH", "alertPolicies/"+regle["name"].split("/")[-1], politique)
            return
    api("POST", "alertPolicies", politique)


def lancer(nom):
    gc("run", "jobs", "execute", nom, "--region="+REGION, "--wait", afficher=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["verifier", "installer", "maj", "tester", "lancer", "planifier", "alertes"])
    parser.add_argument("--rotation", action="store_true", help="Réimporter les trois secrets du .env")
    args = parser.parse_args()
    if args.action in ("lancer", "tester"):
        lancer(JOB)
        return
    compte = prevol()
    if args.action == "verifier":
        return
    if args.action == "alertes":
        alertes(compte)
        return
    if args.action == "maj":
        # Mettre à jour uniquement l'image du job déjà installé.
        image = construire()
        gc("run", "jobs", "update", JOB, "--region="+REGION,
           "--image="+image, afficher=True)
        print("Image mise à jour. Utiliser lancer ou tester.")
        return
    if args.action == "installer":
        env = dotenv_values(RACINE / ".env")
        for nom in [*SECRETS, "S3_BUCKET", "AWS_DEFAULT_REGION"]:
            if not env.get(nom):
                raise RuntimeError("Variable manquante : "+nom)
        if env.get("GEE_PROJECT") != PROJET or "-pooler." in env["DATABASE_URL"]:
            raise RuntimeError("Vérifier GEE_PROJECT et utiliser DATABASE_URL Neon directe")
        if not all(re.fullmatch(r"[a-z0-9.-]+", env[nom]) for nom in ["S3_BUCKET","AWS_DEFAULT_REGION"]):
            raise RuntimeError("Vérifier le bucket et la région AWS")
        gc("services", "enable", *[s+".googleapis.com" for s in (
            "run", "cloudscheduler", "artifactregistry", "cloudbuild", "secretmanager", "iam",
            "earthengine", "monitoring", "logging")], afficher=True)
        image = construire()
        execution = compte_service("demoday-execution")
        horloge = compte_service("demoday-horloge")
        for role in ["roles/earthengine.viewer", "roles/serviceusage.serviceUsageConsumer"]:
            gc("projects", "add-iam-policy-binding", PROJET, "--member=serviceAccount:"+execution,
               "--role="+role, "--condition=None")
        secrets(env, execution, args.rotation)
        deployer_job(JOB, image, execution, horloge, env)
        alertes(compte)
        lancer(JOB)
        print("Tests terminés. Vérifier les bilans, puis exécuter la commande planifier.")
    elif args.action == "planifier":
        # Le déclencheur peut être actif durant un incident Neon : S3 continue
        # de se mettre à jour. Consulter les bilans et tester après rétablissement.
        horloge = compte_service("demoday-horloge")
        planifier(JOB, "0 6 * * 1", horloge)


if __name__ == "__main__":
    try:
        main()
    except RuntimeError as erreur:
        sys.exit(str(erreur))
