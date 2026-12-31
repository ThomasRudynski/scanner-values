"""Suivi de la CLV : relève la juste cote Pinnacle juste avant le coup d'envoi des paris suivis."""
import csv, json, os, sys, urllib.error, urllib.parse, urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

import scanner_values as sv

SUIVI = Path(__file__).with_name("suivi.csv")
CHAMPS = ["releve", "championnat", "match", "debut", "book", "pari", "cote", "juste_cote",
          "avantage_pct", "cloture_juste", "clv_pct", "cloture_releve"]
TOP_SUIVI = 3                         # paris témoins ajoutés à chaque relevé
HORIZON = timedelta(hours=48)         # témoins : matchs des 48 prochaines heures
FENETRE = timedelta(minutes=75)       # début de la prise de cote de clôture
ASSEZ_PROCHE = timedelta(minutes=35)  # au-delà, inutile de relever à nouveau


def lire():
    if not SUIVI.exists():
        return []
    with SUIVI.open(newline="", encoding="utf-8-sig") as f:
        return list(csv.DictReader(f, delimiter=";"))


def ecrire(lignes):
    with SUIVI.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=CHAMPS, delimiter=";")
        w.writeheader()
        w.writerows(lignes)


def cle(v):
    return (v["match"], v["debut"], v["pari"])


def suivre(ecarts, maintenant):
    """Ajoute les values (>= seuil d'alerte) et les meilleurs paris témoins."""
    lignes = lire()
    connus = {cle(l) for l in lignes}
    ajoutes = 0
    for v in sorted(ecarts, key=lambda v: -v["avantage_pct"]):
        value = v["avantage_pct"] >= sv.SEUIL * 100
        proche = sv.heure(v["debut"]) - maintenant <= HORIZON
        if cle(v) in connus or not (value or (proche and ajoutes < TOP_SUIVI)):
            continue
        connus.add(cle(v))
        ajoutes += not value
        lignes.append({**v, "releve": maintenant.isoformat(timespec="seconds"),
                       "cloture_juste": "", "clv_pct": "", "cloture_releve": ""})
    ecrire(lignes)


def a_relever(ligne, maintenant):
    debut = sv.heure(ligne["debut"])
    if not timedelta(0) < debut - maintenant <= FENETRE:
        return False
    pris = ligne["cloture_releve"]
    return not pris or debut - sv.heure(pris) > ASSEZ_PROCHE


def cloturer(lignes, matchs, maintenant):
    for match in matchs:
        books = {b["key"]: b for b in match["bookmakers"]}
        if "pinnacle" not in books or sv.heure(match["commence_time"]) <= maintenant:
            continue
        probas = {}
        for cotes, _ in sv.marches(books["pinnacle"]):
            probas.update(sv.probas_justes(cotes))
        nom = f'{match["home_team"]} - {match["away_team"]}'
        for l in lignes:
            if (l["match"] == nom and l["pari"] in probas
                    and abs(sv.heure(match["commence_time"]) - sv.heure(l["debut"])) < timedelta(hours=12)):
                l["cloture_juste"] = round(1 / probas[l["pari"]], 3)
                l["clv_pct"] = round((float(l["cote"]) * probas[l["pari"]] - 1) * 100, 2)
                l["cloture_releve"] = maintenant.isoformat(timespec="seconds")


def bilan(maintenant):
    closes = [float(l["clv_pct"]) for l in lire() if l["clv_pct"] and sv.heure(l["debut"]) <= maintenant]
    if not closes:
        return "CLV : pas encore de match suivi terminé ou commencé."
    positifs = sum(c > 0 for c in closes)
    return (f"CLV moyenne : {sum(closes) / len(closes):+.2f} % sur {len(closes)} paris suivis "
            f"({positifs} positifs).")


def main():
    lignes = lire()
    maintenant = datetime.now(timezone.utc)
    dus = sorted({l["championnat"] for l in lignes if a_relever(l, maintenant)})
    if not dus:
        print("Aucun coup d'envoi proche : aucun crédit consommé.")
        return
    echec = False
    for championnat in dus:
        params = urllib.parse.urlencode({"apiKey": os.environ["ODDS_API_KEY"].strip(), "regions": "eu",
                                         "markets": sv.MARCHES.get(championnat, "h2h"), "oddsFormat": "decimal",
                                         "bookmakers": "pinnacle"})
        url = f"https://api.the-odds-api.com/v4/sports/{championnat}/odds/?{params}"
        try:
            with urllib.request.urlopen(url, timeout=30) as r:
                cloturer(lignes, json.load(r), maintenant)
                print(f"{championnat} : clôture relevée, {r.headers.get('x-requests-remaining')} crédits restants")
        except (OSError, ValueError) as e:
            print(f"{championnat} : {type(e).__name__}")
            echec = True
    ecrire(lignes)
    if echec:
        sys.exit(1)


if __name__ == "__main__":
    main()
