"""
Branchement sur le SI SIAO (copie de test) : à la fin de l'appel, la conversation est analysée et le
pré-dossier est envoyé au SI SIAO, qui le place aussitôt dans la file d'attente MIKI des écoutants.

Rien ne change si SISIAO_URL n'est pas défini dans .env (le dossier sessions/ reste la seule sortie).
  SISIAO_URL=http://127.0.0.1:8000     # le SI SIAO qui tourne sur le même poste
  MIKI_JETON=…                          # facultatif : même valeur côté SI SIAO s'il est sur une autre machine

L'analyse est faite par le même modèle que la fiche (cascade/fiche.py, FICHE=groq ou openai), avec des
consignes propres au SI SIAO : ménage complet (accompagnants, enfants), grossesse, handicap, urgence,
langue. Résultat et réponse du SI SIAO : sessions/<appel>/sisiao.json.

Aucun appel ne doit manquer au SI SIAO : la transcription est gardée pendant l'appel (sessions/<appel>/appel.json)
et, à chaque démarrage du serveur, rattraper() renvoie les appels qui n'ont pas été acceptés (serveur coupé
en fin d'appel, SI SIAO injoignable…).
"""

from __future__ import annotations

import asyncio
import json
import re
from datetime import datetime
from pathlib import Path

import httpx

from commun.config import env

from . import fiche as fiche_dossier

CONSIGNES = """Tu prépares le pré-dossier d'un appel au 115 (urgence sociale) pour le SI SIAO, à partir de sa transcription : « IA » est l'assistant vocal, « Appelant » est la personne.
La transcription automatique du téléphone fait des erreurs : fie-toi d'abord à ce que l'appelant a confirmé, en particulier l'orthographe épelée des noms.
Réponds uniquement par un objet JSON valide, avec exactement ces clés :
- "source" : "Usager" si la personne appelle pour elle-même, "Tiers" si quelqu'un appelle pour elle, "Maraude" si c'est une équipe de maraude ;
- "personnes" : liste de toutes les personnes du ménage qui ont besoin d'un hébergement, la personne concernée en premier (pas le tiers qui appelle), puis chaque personne qui l'accompagne (conjoint, enfant…). Pour chacune : "nom" et "prenom" (écrits normalement, null si inconnus), "sexe" ("Homme", "Femme" ou null), "date_naissance" (AAAA-MM-JJ si la date complète est dite, sinon null), "annee_naissance" (AAAA si seule l'année est dite, sinon null), "age" (entier si seul l'âge est dit, sinon null), "enceinte" (true seulement si dit), "date_terme" (AAAA-MM-JJ, déduite du mois de grossesse si dit, sinon null), "pmr" (true seulement si un fauteuil roulant ou une mobilité réduite est dit), "handicap" (texte court ou null). Un enfant dont on ne connaît que l'âge est une personne avec seulement son âge ;
- "ville" : la ville où elle se trouve, ou null ; "code_postal" : seulement s'il a été dit, sinon null ; "adresse" : l'adresse où elle est hébergée ou habite (numéro et rue), ou, si elle est à la rue, l'endroit où elle passe la nuit (rue, repère), sinon null ;
- "motif" : la raison de l'appel, parmi "Demande d'hébergement", "Demande de prestation maraude", "Signalement d'une personne", "Actualisation de la situation", "Changement de prise en charge", "Besoin d'informations", "Demande de certificat d'hébergement", "Besoins d'écoute sociale", "Autre" ;
- "maraude" : pour une demande de maraude, {"besoins": parmi "denrées", "boisson", "matériel", "commentaire": précision utile à l'équipe ou null}, sinon null ;
- "telephone_rappel" : un autre numéro donné pour la rappeler, sinon null ; "rappel_impossible" : true si elle a dit qu'on ne peut pas la rappeler à ce numéro ;
- "animaux" : {"Chien": n, "Chat": n, "Autres": n} pour les animaux qui l'accompagnent, {} sinon ;
- "urgence_vitale" : true seulement si l'appelant a décrit un danger vital immédiat ; "urgence_detail" : ce danger en une phrase, ou null ;
- "autre_vulnerabilite" : un problème de santé, une sortie d'hôpital ou une autre fragilité sérieuse dite par l'appelant, en une phrase, ou null. N'y mets jamais la grossesse, le handicap, l'âge des enfants ni la mobilité : ils sont déjà dans "personnes" ;
- "langue" : la langue parlée par l'appelant, en français (« Français », « Anglais »…) ; "niveau_francais" : "Courant", "Quelques mots" ou "Aucun" ; "interprete" : true si un interprète sera nécessaire ;
- "animal" : "Oui" si l'appelant a un animal avec lui, "Non" s'il a dit ne pas en avoir, sinon null ;
- "resume" : toujours en français, même si l'appel était dans une autre langue ; trois phrases au plus, factuelles, pour l'écoutant qui rappellera : la raison de l'appel et ce que la personne attend, sa situation (à la rue ou hébergée chez quelqu'un, et jusqu'à quand), et qui appelle si c'est un tiers ;
- "a_verifier" : parmi "nom", "prenom", "date_naissance", "telephone", "adresse", ceux dont la réponse est incertaine (orthographe non confirmée, âge approximatif, rappel impossible à ce numéro, lieu imprécis), ou [].
N'invente rien et n'interprète rien : null pour toute information inconnue ou refusée."""


# L'appelant demande s'il reste des places (« il y a de la place ce soir ? », « vous avez des lits ? »).
# « place de la République » ne suffit pas : il faut une tournure de question ou « libre / disponible ».
DEMANDE_PLACES = re.compile(
    r"\b(places?|lits?|de la place)\b.{0,30}\b(libres?|disponibles?|dispo|ce soir|pour (moi|nous|dormir))"
    r"|\b(reste|restent|y a|y a-t-il|il y a|avez-vous|vous avez|ya)\b.{0,25}\b(places?|lits?|de la place)\b", re.I)


async def places(profil) -> str:
    """Pendant l'appel : y a-t-il des places libres compatibles ce soir ? Réponse du SI SIAO, en une
    note pour le penseur (oui ou non, sans nombre ni structure : l'attribution reste à l'écoutant)."""
    url = env("SISIAO_URL").rstrip("/")
    debut = "Note interne (ne la lis jamais) : l'appelant demande s'il y a des places. "
    fin = " Réponds en une ou deux phrases, sans nombre ni nom de structure, puis reprends tes questions."
    if not url:
        return debut + "Tu n'as pas accès aux places : dis que l'écoutant qui le rappellera pourra le lui dire." + fin
    if not isinstance(profil, dict) or not (profil.get("adultes") or profil.get("enfants") or profil.get("ages_enfants")):
        return debut + ("Tu ne sais pas encore qui a besoin d'un hébergement : dis-le simplement et demande-le, "
                        "puis tu pourras regarder les places.") + fin
    try:
        entetes = {"X-Miki-Jeton": env("MIKI_JETON")} if env("MIKI_JETON") else {}
        async with httpx.AsyncClient(timeout=2) as client:
            r = await client.post(f"{url}/api/miki/places", json=profil, headers=entetes)
        r.raise_for_status()
        j = r.json()
    except Exception:
        return debut + "Le logiciel du 115 ne répond pas : dis que l'écoutant pourra le lui dire en le rappelant." + fin
    if j.get("disponible"):
        etat = (f"Le SI SIAO indique qu'il y a en ce moment des places libres compatibles avec son ménage ({j.get('profil')}). "
                "Dis-le, et précise que c'est l'écoutant qui pourra lui en attribuer une en le rappelant ; ne promets rien.")
    else:
        etat = (f"Le SI SIAO indique qu'il n'y a pas, en ce moment, de place libre compatible avec son ménage ({j.get('profil')}). "
                "Dis-le franchement, et précise que son dossier est quand même transmis à un écoutant, qui le rappellera.")
    return debut + etat + fin


def _resume(analyse: dict) -> str:
    """Le SI SIAO n'a pas de case « motif » dans le pré-dossier MIKI : le motif et les besoins de maraude
    ouvrent le résumé, que l'écoutant lit en premier."""
    tete = []
    if isinstance(analyse.get("motif"), str) and analyse["motif"]:
        tete.append(f"Motif : {analyse['motif']}.")
    m = analyse.get("maraude")
    if isinstance(m, dict) and (m.get("besoins") or m.get("commentaire")):
        besoins = m.get("besoins") if isinstance(m.get("besoins"), list) else [m.get("besoins")] if m.get("besoins") else []
        tete.append("Maraude : " + ", ".join(map(str, besoins)) + (f" ({m['commentaire']})" if m.get("commentaire") else "") + ".")
    return " ".join(tete + [str(analyse.get("resume") or "")]).strip()


def _personnes(liste) -> list[dict]:
    annee = datetime.now().year
    out = []
    for p in liste or []:
        if not isinstance(p, dict):
            continue
        q = {k: p.get(k) for k in ("nom", "prenom", "sexe", "enceinte", "date_terme", "pmr", "handicap")
             if p.get(k) not in (None, "", False)}
        if isinstance(p.get("date_naissance"), str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", p["date_naissance"]):
            q["date_naissance"] = p["date_naissance"]
        elif str(p.get("annee_naissance") or "").isdigit() and 1900 < int(p["annee_naissance"]) <= annee:
            q["annee_naissance"] = str(int(p["annee_naissance"]))
        elif isinstance(p.get("age"), (int, float)) and 0 <= p["age"] < 120:
            q["annee_naissance"] = str(annee - int(p["age"]))
        out.append(q)
    return out


def sauver_appel(dossier: Path, historique: list[dict], telephone: str, debut: datetime) -> None:
    """Garde la transcription sur disque, pour que rattraper() puisse renvoyer l'appel si le serveur est coupé."""
    lignes = [{"role": m["role"], "content": m["content"]} for m in historique
              if m.get("role") in ("user", "assistant") and (m.get("content") or "").strip()]
    tmp = dossier / "appel.json.tmp"
    tmp.write_text(json.dumps({"telephone": telephone, "debut": debut.isoformat(), "lignes": lignes}, ensure_ascii=False))
    tmp.replace(dossier / "appel.json")


def _accepte(dossier: Path) -> bool:
    try:
        return json.loads((dossier / "sisiao.json").read_text())["reponse"]["statut"] == 200
    except Exception:
        return False


async def transmettre(historique: list[dict], telephone: str, debut: datetime, journal, duree: float | None = None) -> None:
    """Analyse l'appel et l'envoie au SI SIAO. Ne lève jamais : tout est noté dans le journal."""
    url = env("SISIAO_URL").rstrip("/")
    if not any(m["role"] == "user" for m in historique):
        return
    try:
        sauver_appel(journal.dossier, historique, telephone, debut)
    except Exception as e:
        journal.log("SI SIAO", f"transcription non gardée : {e!r}"[:200])
    if not url:
        return
    if _accepte(journal.dossier):  # déjà dans la file : pas de doublon
        return
    trace = {"envoye": None, "reponse": None}
    try:
        analyse = await fiche_dossier.rediger(historique, CONSIGNES)
        a_verifier = list(analyse.get("a_verifier") or [])
        if analyse.get("rappel_impossible") and "telephone" not in a_verifier:
            a_verifier.append("telephone")
        donnees = {
            "telephone": analyse.get("telephone_rappel") or telephone or "",
            "source": analyse.get("source") or "Usager",
            "duree_secondes": round(duree if duree is not None else (datetime.now() - debut).total_seconds()),
            "personnes": _personnes(analyse.get("personnes")),
            "transcription": fiche_dossier.transcription(historique),
            "a_verifier": a_verifier,
            "resume": _resume(analyse),
            **{k: analyse.get(k) for k in ("urgence_vitale", "urgence_detail", "autre_vulnerabilite", "langue",
                                          "niveau_francais", "interprete", "animal", "animaux",
                                          "ville", "code_postal", "adresse")},
        }
        trace["envoye"] = {k: v for k, v in donnees.items() if k != "transcription"}
        entetes = {"X-Miki-Jeton": env("MIKI_JETON")} if env("MIKI_JETON") else {}
        async with httpx.AsyncClient(timeout=20) as client:
            r = await client.post(f"{url}/api/miki/appels", json=donnees, headers=entetes)
        trace["reponse"] = {"statut": r.status_code, "corps": r.json() if "json" in r.headers.get("content-type", "") else r.text[:300]}
        if r.status_code == 200:
            j = r.json()
            journal.log("SI SIAO", f"pré-dossier {j['numero']} dans la file ({j['profil']}, {j['places']} place(s) compatibles)")
            print(f"📋 SI SIAO : pré-dossier {j['numero']} ajouté à la file d'attente MIKI")
        else:
            journal.log("SI SIAO", f"refusé ({r.status_code}) : {str(trace['reponse']['corps'])[:200]}")
            print(f"⚠️  SI SIAO : envoi refusé ({r.status_code})")
    except Exception as e:
        trace["erreur"] = repr(e)[:300]
        journal.log("SI SIAO", f"non transmis : {e!r}"[:300])
        print(f"⚠️  SI SIAO : non transmis ({e.__class__.__name__})")
    (journal.dossier / "sisiao.json").write_text(json.dumps(trace, ensure_ascii=False, indent=2))


class _JournalRattrapage:
    """Ajoute les lignes au journal.txt d'un appel déjà terminé."""

    def __init__(self, dossier: Path, t: float) -> None:
        self.dossier = dossier
        self._t = t

    def log(self, ev: str, info: str = "") -> None:
        with (self.dossier / "journal.txt").open("a", encoding="utf-8") as f:
            f.write(f"{self._t:7.2f}s  {ev:11s} {info} (rattrapage du {datetime.now():%d/%m %H:%M})\n")


async def rattraper(racine: Path | None = None) -> None:
    """Au démarrage du serveur : renvoie au SI SIAO chaque appel gardé (appel.json) qu'il n'a pas accepté."""
    if not env("SISIAO_URL"):
        return
    racine = racine or Path(__file__).resolve().parent.parent / "sessions"
    for dossier in sorted(racine.glob("*/")):
        if not (dossier / "appel.json").exists() or _accepte(dossier):
            continue
        try:
            a = json.loads((dossier / "appel.json").read_text())
            debut = datetime.fromisoformat(a["debut"])
            fin = datetime.fromtimestamp((dossier / "journal.txt").stat().st_mtime) if (dossier / "journal.txt").exists() else None
            duree = (fin - debut).total_seconds() if fin and fin > debut else None
        except Exception as e:
            print(f"⚠️  SI SIAO : {dossier.name} illisible ({e.__class__.__name__})")
            continue
        print(f"🔁 SI SIAO : renvoi de l'appel {dossier.name}")
        await transmettre(a["lignes"], a.get("telephone", ""), debut, _JournalRattrapage(dossier, duree or 0), duree)
        await asyncio.sleep(0)
