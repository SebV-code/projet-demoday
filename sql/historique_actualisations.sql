CREATE TABLE IF NOT EXISTS historique_actualisations (
    id BIGSERIAL PRIMARY KEY,
    execution TEXT NOT NULL,
    pipeline TEXT NOT NULL,
    date_debut TIMESTAMPTZ NOT NULL,
    date_fin TIMESTAMPTZ,
    statut TEXT NOT NULL,
    fichiers_actualises INTEGER,
    lignes_traitees INTEGER,
    derniere_date DATE,
    jours_manquants INTEGER,
    message_erreur TEXT
);
