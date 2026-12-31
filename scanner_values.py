"""Scanner de values : compare les cotes FR à la juste cote Pinnacle (vainqueur du match).
Un relevé par exécution ; la planification est dans .github/workflows/scan.yml."""
import csv, json, os, sys, urllib.error, urllib.parse, urllib.request
from datetime import datetime, timezone
from pathlib import Path

# --- Réglages ---
CHAMPIONNATS = ["soccer_epl", "soccer_france_ligue_one", "soccer_spain_la_liga"]
MARCHES = {}  # ex. {"soccer_epl": "h2h,totals"} ; "h2h" seul par défaut (totaux FR quasi absents de l'API)
SEUIL = 0.02            # alerte à partir de +2 %
FRAICHEUR_MAX_S = 300   # écart maximal d'horodatage entre Pinnacle et la cote FR
FRANCAIS = {"winamax_fr", "betclic_fr", "unibet_fr", "pmu_fr"}
JOURNAL = Path(__file__).with_name("values.csv")
RELEVE = Path(__file__).with_name("releve.csv")   # tous les écarts du dernier relevé
TOP = 10


def heure(texte):
    return datetime.fromisoformat(texte.replace("Z", "+00:00"))


def marche_1n2(bookmaker):
    for m in bookmaker["markets"]:
        if m["key"] == "h2h":
            maj = m.get("last_update") or bookmaker.get("last_update")
            return {o["name"]: o["price"] for o in m["outcomes"]}, heure(maj)
    return None


def probas_justes(cotes):
    """Retrait de marge par la méthode puissance : p = (1/cote)^k, avec k tel que la somme fasse 1.
    Retire proportionnellement plus de marge aux outsiders qu'aux favoris."""
    bas, haut = 0.0, 100.0
    for _ in range(100):
        k = (bas + haut) / 2
        if sum((1 / c) ** k for c in cotes.values()) > 1:
            bas = k
        else:
            haut = k
    return {issue: (1 / c) ** k for issue, c in cotes.items()}


def marches(bookmaker):
    """Marchés complets : vainqueur du match et, ligne par ligne, plus/moins (même ligne exigée)."""
    resultat = []
    for m in bookmaker["markets"]:
        maj = heure(m.get("last_update") or bookmaker.get("last_update"))
        if m["key"] == "h2h":
            resultat.append(({o["name"]: o["price"] for o in m["outcomes"]}, maj))
        elif m["key"] == "totals":
            lignes = {}
            for o in m["outcomes"]:
                sens = "Plus de" if o["name"] == "Over" else "Moins de"
                lignes.setdefault(o["point"], {})[f'{sens} {o["point"]}'] = o["price"]
            resultat += [(cotes, maj) for cotes in lignes.values() if len(cotes) == 2]
    return resultat


def chercher_values(matchs, maintenant, seuil=SEUIL):
    values = []
    for match in matchs:
        if heure(match["commence_time"]) <= maintenant:
            continue  # pas de live
        books = {b["key"]: b for b in match["bookmakers"]}
        if "pinnacle" not in books:
            continue
        ref = {}  # issue -> (probabilité juste, horodatage Pinnacle)
        for cotes, maj in marches(books["pinnacle"]):
            ref.update({issue: (p, maj) for issue, p in probas_justes(cotes).items()})
        for cle in FRANCAIS & books.keys():
            for cotes, maj in marches(books[cle]):
                for issue, cote in cotes.items():
                    if issue not in ref or abs((maj - ref[issue][1]).total_seconds()) > FRAICHEUR_MAX_S:
                        continue
                    proba = ref[issue][0]
                    avantage = cote * proba - 1
                    if avantage >= seuil:
                        values.append({
                            "match": f'{match["home_team"]} - {match["away_team"]}',
                            "debut": match["commence_time"], "book": cle, "pari": issue,
                            "cote": cote, "juste_cote": round(1 / proba, 3),
                            "avantage_pct": round(avantage * 100, 2),
                        })
    return sorted(values, key=lambda v: -v["avantage_pct"])


def tennis_en_cours(cle_api):
    """Tournois de tennis ouverts aux paris (appel non décompté du quota)."""
    url = "https://api.the-odds-api.com/v4/sports/?" + urllib.parse.urlencode({"apiKey": cle_api})
    try:
        with urllib.request.urlopen(url, timeout=30) as r:
            return [sp["key"] for sp in json.load(r)
                    if sp["key"].startswith("tennis_") and sp.get("active") and not sp.get("has_outrights")]
    except (OSError, ValueError) as e:
        print(f"Tennis : liste indisponible ({type(e).__name__})")
        return []


def diagnostic(matchs, compte):
    """Par opérateur FR : matchs reçus, matchs écartés car cote trop ancienne, retard maximal."""
    for match in matchs:
        books = {b["key"]: b for b in match["bookmakers"]}
        ref = marche_1n2(books["pinnacle"]) if "pinnacle" in books else None
        for cle in FRANCAIS:
            marche = marche_1n2(books[cle]) if cle in books else None
            if not marche:
                continue
            c = compte.setdefault(cle, [0, 0, 0])
            c[0] += 1
            if ref:
                retard = abs((marche[1] - ref[1]).total_seconds())
                c[1] += retard > FRAICHEUR_MAX_S
                c[2] = max(c[2], round(retard / 60))


def relever(cle_api, championnat):
    params = urllib.parse.urlencode({"apiKey": cle_api, "regions": "fr,eu",
                                     "markets": MARCHES.get(championnat, "h2h"), "oddsFormat": "decimal"})
    url = f"https://api.the-odds-api.com/v4/sports/{championnat}/odds/?{params}"
    with urllib.request.urlopen(url, timeout=30) as r:
        return json.load(r), r.headers.get("x-requests-remaining")


def telegram(texte):
    data = urllib.parse.urlencode({"chat_id": os.environ["TELEGRAM_CHAT_ID"], "text": texte}).encode()
    url = f'https://api.telegram.org/bot{os.environ["TELEGRAM_TOKEN"]}/sendMessage'
    try:
        urllib.request.urlopen(url, data, timeout=30)
        return True
    except OSError as e:
        print(f"Envoi Telegram impossible ({type(e).__name__}).")
        return False


def identifiant(v):
    return (v["match"], v["debut"], v["book"], v["pari"], str(v["cote"]))


def deja_signalees():
    if not JOURNAL.exists():
        return set()
    with JOURNAL.open(newline="", encoding="utf-8-sig") as f:
        return {identifiant(ligne) for ligne in csv.DictReader(f, delimiter=";")}


def noter(value):
    nouveau = not JOURNAL.exists()
    ligne = {"releve": datetime.now().isoformat(timespec="seconds"), **value}
    with JOURNAL.open("a", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=ligne, delimiter=";")
        if nouveau:
            w.writeheader()
        w.writerow(ligne)


def resume(toutes):
    """Les meilleurs écarts, même négatifs ; un pari = une ligne avec sa meilleure cote."""
    paris = {}
    for v in sorted(toutes, key=lambda v: -v["avantage_pct"]):
        cle = (v["match"], v["debut"], v["pari"])
        if cle not in paris:
            paris[cle] = {**v, "books": [v["book"]]}
        elif v["cote"] == paris[cle]["cote"]:
            paris[cle]["books"].append(v["book"])
    return [f'{v["avantage_pct"]:+.2f} % | {v["match"]} | {v["pari"]} @ {v["cote"]} '
            f'({", ".join(b.removesuffix("_fr") for b in sorted(v["books"]))}) | juste {v["juste_cote"]}'
            for v in list(paris.values())[:TOP]]


def ecrire_releve(toutes):
    if not toutes:
        return
    with RELEVE.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=toutes[0], delimiter=";")
        w.writeheader()
        w.writerows(sorted(toutes, key=lambda v: -v["avantage_pct"]))


def main():
    cle_api = os.environ["ODDS_API_KEY"].strip()
    deja = deja_signalees()
    reussis, restant, total, echec_envoi = 0, "?", 0, False
    toutes = []
    compte = {}
    championnats = CHAMPIONNATS + tennis_en_cours(cle_api)
    for championnat in championnats:
        try:
            matchs, restant = relever(cle_api, championnat)
        except urllib.error.HTTPError as e:
            print(f"{championnat} : erreur {e.code} (401 = clé refusée ou quota épuisé)")
            continue
        except (OSError, ValueError) as e:
            print(f"{championnat} : {type(e).__name__}")
            continue
        reussis += 1
        diagnostic(matchs, compte)
        ecarts = chercher_values(matchs, datetime.now(timezone.utc), seuil=-1)
        for v in ecarts:
            v["championnat"] = championnat
        toutes += ecarts
        values = [v for v in ecarts if v["avantage_pct"] >= SEUIL * 100]
        print(f"{championnat} : {len(values)} value(s), {restant} crédits restants")
        for v in values:
            if identifiant(v) in deja:
                continue
            message = (f'+{v["avantage_pct"]} % | {v["match"]} | {v["pari"]} @ {v["cote"]} '
                       f'chez {v["book"]} (juste cote {v["juste_cote"]})')
            print("  " + message)
            if telegram(message):
                deja.add(identifiant(v))
                noter(v)
                total += 1
            else:
                echec_envoi = True
    ecrire_releve(toutes)
    import clv
    maintenant = datetime.now(timezone.utc)
    clv.suivre(toutes, maintenant)
    bilan = (f"Relevé : {reussis}/{len(championnats)} championnats, {len(toutes)} cotes comparées, "
             f"{total} nouvelle(s) value(s), {restant} crédits restants.")
    couverture = "\n".join(
        f"{b.removesuffix('_fr')} : {c[0]} matchs, {c[1]} écartés (retard max {c[2]} min)"
        for b in sorted(FRANCAIS) for c in [compte.get(b, [0, 0, 0])])
    texte = "\n\n".join([bilan, couverture, clv.bilan(maintenant), *resume(toutes)])
    print(texte)
    if not telegram(texte):
        echec_envoi = True
    if not reussis or echec_envoi:
        sys.exit(1)


if __name__ == "__main__":
    main()
