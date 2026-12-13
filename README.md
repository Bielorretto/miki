<!-- VIDÉO DE PRÉSENTATION : sur GitHub, modifier ce fichier et glisser la vidéo ici, à la place de ce commentaire. -->

# Miki

**Prototype d'assistante vocale pour le 115.** Miki décroche les appels que les écoutants ne peuvent pas prendre, recueille la situation de l'appelant et transmet un pré-dossier au SI SIAO, où un écoutant le rappelle. La vidéo ci-dessus présente le projet ; ce README explique le code.

[English version below](#miki-english)

- [La stack actuelle](#la-stack-actuelle)
- [L'architecture en cascade](#larchitecture-en-cascade)
- [Les programmes](#les-programmes)
- [Passer à une architecture souveraine](#passer-à-une-architecture-souveraine)
- [Branchement au SI SIAO](#branchement-au-si-siao)
- [Installation et lancement](#installation-et-lancement)
- [Les fichiers](#les-fichiers)

## La stack actuelle

Aujourd'hui, Miki répond au téléphone avec **GPT-Live** (programme 5) : un seul modèle écoute et parle en même temps, ce qui donne la conversation la plus naturelle.

```
Appelant ──☎──> Twilio ──son──> tunnel Cloudflare ──> serveur (live/serveur.py) ──son──> GPT-Live (OpenAI)
                  <──son──                                     <──son──
                                                       │
                                         fin d'appel   ├──> fiche du dossier (GPT-5.5)       → sessions/
                                                       └──> pré-dossier (gpt-oss sur Groq)  → SI SIAO
```

Un appel se déroule en trois temps :

1. **Le téléphone.** Twilio porte le numéro. Quand quelqu'un appelle, il envoie le son de l'appel (μ-law, 8 kHz) au serveur, en continu et dans les deux sens.
2. **La conversation.** Le serveur relie l'appel à GPT-Live (`gpt-live-1.1`, voix « brise »), sans recoder le son. GPT-Live gère seul les tours de parole, les « mhmm », les interruptions et le bruit. Il suit les consignes du 115 (`commun/roles.py`) et confie les questions qui demandent de réfléchir à GPT-5.5, en coulisses, sans couper la conversation.
3. **Le dossier.** À la fin de l'appel, GPT-5.5 rédige la fiche à partir de la transcription (`sessions/`), et le pré-dossier est envoyé au SI SIAO, qui le place dans la file d'attente des écoutants.

| Brique | Rôle | Fichier | Ce qu'elle voit de l'appel |
|---|---|---|---|
| Twilio | Numéro de téléphone, transport du son | `appel/twilio.py` | Le son et le numéro de l'appelant |
| Cloudflare | Tunnel vers le serveur | `appel/serveur.py` | Le son, en transit |
| GPT-Live, GPT-5.5 (OpenAI) | Conversation, fiche | `live/serveur.py` | Tout : la voix et ce qui est dit |
| gpt-oss sur Groq | Pré-dossier SI SIAO | `cascade/sisiao.py` | La transcription |
| Serveur | Pont, journal, enregistrement | `live/serveur.py`, `commun/journal.py` | Tout (`sessions/`, jamais versionné) |

### Pourquoi un tunnel Cloudflare

Le serveur tourne sur un ordinateur personnel, qui n'est pas joignable depuis Internet : il n'a pas d'adresse publique (box, réseau mobile), et les connexions entrantes sont bloquées. Au lancement, le serveur démarre `cloudflared`, qui ouvre une connexion **sortante** vers Cloudflare et reçoit une adresse publique (`https://….trycloudflare.com`). Tout ce qui arrive à cette adresse redescend jusqu'au serveur.

- L'adresse change à chaque lancement : le numéro Twilio est rebranché automatiquement.
- Un jeton secret dans l'adresse empêche quiconque d'autre de se brancher sur les appels.
- Le tunnel passe en `http2` (TCP) : les réseaux mobiles coupent l'UDP de QUIC au bout de quelques secondes.
- Une fois le serveur hébergé sur une machine en ligne avec une adresse fixe, le tunnel n'a plus de raison d'être.

## L'architecture en cascade

La cascade (programmes 2 et 4) sépare la conversation en trois briques : une **oreille** qui transcrit, un **penseur** qui répond, une **voix** qui parle. Elle demande de gérer soi-même les tours de parole, mais chaque brique peut être changée : c'est elle qui permet une version souveraine.

```
Appelant ──> Twilio ──> tunnel ──> serveur (appel/serveur.py)
                                        │
             Écoute locale : Silero (voix humaine ?) + volume + Smart Turn (phrase finie ?)
                                        │
             Oreille : Deepgram nova-3 ──> texte
                                        │
             Filtre + juge (gpt-oss-20b) : est-ce bien l'appelant ?
                                        │
             Penseur (gpt-oss-120b sur Groq)  <── note du suivi : déjà dit, refusé, manquant
                                        │
             Voix : ElevenLabs (Lucie) ──> Twilio ──> appelant
                                        │  fin de l'appel
             Fiche (gpt-oss-120b) + pré-dossier SI SIAO
```

| Étape | Technologie | Rôle |
|---|---|---|
| Détection de la voix | Silero VAD + volume, **en local** | Distingue une voix humaine du bruit (rue, métro, télé) |
| Fin de tour | Smart Turn v3, **en local** | Dit, d'après l'intonation, si la phrase est finie |
| Oreille | Deepgram nova-3 | Transcrit la voix en texte, en continu |
| Juge | gpt-oss-20b sur Groq | Vérifie que ce qui est entendu vient de l'appelant, pas d'une télé ou d'une annonce |
| Penseur | gpt-oss-120b sur Groq (secours OpenAI) | Mène la conversation ; la voix commence dès sa première phrase |
| Suivi | gpt-oss-20b sur Groq, en fond | Tient à jour ce qui est acquis, refusé ou manquant, pour que le penseur ne redemande rien |
| Voix | ElevenLabs (voix Lucie) | Donne sa voix à Miki |
| Fiche | gpt-oss-120b sur Groq (secours OpenAI) | Rédige le dossier à la fin de l'appel ; `null` pour toute information inconnue |

Le penseur, le juge et le suivi acceptent déjà OpenAI, Groq ou **Mistral** (`--penseur`, `--juge`, `SUIVI` dans `.env`).

Contre le bruit et les interruptions : seul l'audio utile part à la transcription ; un filtre ignore les textes vides, l'écho de Miki et les phrases coupées ; si l'appelant parle, la voix de Miki baisse puis ne s'arrête que si de vrais mots confirment l'interruption ; les phrases fixes (« Pardon, pouvez-vous répéter ? ») sont pré-enregistrées.

## Les programmes

`bash lancer.sh` affiche un menu :

| Choix | Programme | À quoi il sert |
|---|---|---|
| 5 | `live` | **Programme principal** : Miki au téléphone avec GPT-Live |
| 4 | `appel` | La cascade au téléphone : l'architecture visée pour une version souveraine |
| 2 | `cascade` | La même cascade, au micro de l'ordinateur ou du téléphone (sans ligne téléphonique) |
| 1 | `realtime` | **Comparaison** : OpenAI Realtime, au micro, pour comparer voix et latence |
| 3 | `eleven` | **Comparaison** : ElevenLabs Realtime, au micro (réutilise le code du programme 1) |

## Passer à une architecture souveraine

Un appel au 115 contient des données parmi les plus sensibles : identité et numéro d'une personne vulnérable, lieu où elle dort, santé (grossesse, handicap), enfants, parfois violences. Le RGPD les classe en données sensibles (article 9), et le stockage de données de santé exige un hébergeur certifié **HDS**. Le client naturel est public : le SI SIAO dépend de l'État (DIHAL).

Or toutes les briques actuelles sont américaines (Twilio, Cloudflare, OpenAI, Groq, Deepgram) ou non françaises (ElevenLabs). Pour un déploiement réel, il faut passer en souverain. La cascade le permet brique par brique :

| Brique | Aujourd'hui | Piste souveraine | Dans le code |
|---|---|---|---|
| Oreille | GPT-Live, ou Deepgram (cascade) | **Gradium** (Paris) | À écrire : `cascade/stt_gradium.py`, sur le modèle de `stt_deepgram.py` |
| Penseur, juge, suivi | GPT-Live et GPT-5.5, ou Groq (cascade) | **Mistral** | Prêt : `--penseur mistral --juge mistral`, `SUIVI=mistral` |
| Fiche et pré-dossier | GPT-5.5, Groq | **Mistral** | À ajouter dans `cascade/fiche.py` (Groq et OpenAI seulement) |
| Voix | GPT-Live, ou ElevenLabs (cascade) | **Gradium** | À écrire : `cascade/tts_gradium.py`, sur le modèle de `tts_elevenlabs.py` |
| Téléphone | Twilio | Un opérateur français (SIP) | Contrat et raccordement, puis adaptation de `appel/` |
| Hébergement | Ordinateur personnel + tunnel Cloudflare | Hébergeur certifié HDS | Déploiement ; le tunnel disparaît |

**Gradium** est une entreprise française (issue du laboratoire Kyutai) qui fait à la fois la transcription et la synthèse vocale en temps réel, en français, avec détection de fin de phrase. Avec **Mistral** pour le penseur, la cascade Gradium → Mistral → Gradium ne repose que sur deux fournisseurs français. La détection de la voix et la fin de tour tournent déjà en local.

Ce qui manque surtout, ce sont des clés d'API pour écrire et tester les deux briques Gradium et la fiche Mistral.

## Branchement au SI SIAO

Le SI SIAO est le logiciel des écoutants du 115. Le repo `SI-SIAO` en contient une copie de test (données fictives), avec une file d'attente MIKI. Si `SISIAO_URL` est défini dans `.env` :

- **à la fin de chaque appel**, `cascade/sisiao.py` analyse la transcription et envoie le pré-dossier (`POST /api/miki/appels`) : il entre aussitôt dans la file des écoutants ;
- **pendant l'appel** (cascade seulement), si l'appelant demande s'il reste des places, le penseur interroge le SI SIAO (`POST /api/miki/places`) et répond sans nombre ni nom de structure ;
- un appel que le SI SIAO n'a pas accepté (serveur coupé, SI SIAO éteint) est renvoyé au prochain démarrage ; `renvoyer.py` renvoie un appel à la main.

Sans `MIKI_JETON`, le SI SIAO n'accepte que les appels venant de la même machine ; avec, les deux côtés doivent avoir la même valeur.

## Installation et lancement

Prérequis : Python 3, un compte Twilio avec un numéro, et les clés du programme choisi (OpenAI pour le 5 ; Groq, Deepgram, ElevenLabs et OpenAI en secours pour la cascade). La liste complète est dans `.env.example`.

```bash
bash lancer.sh        # la 1re fois : installe tout (venv, dépendances, modèles) et crée .env
                      # mets tes clés dans .env (jamais dans le code), puis relance
bash lancer.sh 5      # Miki au téléphone (GPT-Live) : laisse tourner, puis appelle le numéro Twilio
bash lancer.sh 5 --appeler +336XXXXXXXX   # ou c'est Miki qui appelle ce numéro
```

Sur Mac, `pc/installer_mac.sh` installe tout (il faut aussi `brew install cloudflared`) ; sur Android, `telephone/1_dans_termux.sh` puis `telephone/2_installer.sh`. Options de la cascade :

```bash
--penseur groq|openai|mistral   # penseur (défaut groq)
--juge groq|openai|mistral      # juge (défaut groq)
--role 115|libre                # consignes (défaut 115)
--langue fr|en|multi            # langue parlée (défaut fr)
--audio fichier:essai.wav       # test sans micro : le fichier sert de micro
```

Chaque appel crée un dossier `sessions/<date>_<programme>/` (jamais versionné) : `fiche.json` (le dossier), `journal.txt` (tout ce qui s'est passé, à la milliseconde), `session.json` (la conversation), `micro.wav` et `ia.wav`, et `sisiao.json` (l'envoi au SI SIAO).

Pour rendre le numéro Twilio à sa configuration d'avant : `.venv/bin/python -m appel.twilio --remettre`.

## Les fichiers

```
live/        programme 5 : pont Twilio ⇄ GPT-Live (programme principal)
appel/       serveur téléphonique de la cascade, tunnel Cloudflare, branchement du numéro Twilio
cascade/     oreille Deepgram, penseur, voix ElevenLabs, fiche (fiche.py), envoi au SI SIAO (sisiao.py)
commun/      écoute, audio, filtre, juge, empreinte vocale, conversation, consignes (roles.py), journal
realtime/    programme 1 : comparaison avec OpenAI Realtime
eleven/      programme 3 : comparaison avec ElevenLabs Realtime
pc/          installation sur Mac
telephone/   installation sur Android (Termux + Debian)
outils/      tester_ecoute.py : passe un WAV dans l'écoute et montre ses décisions
lancer.sh    une seule commande pour tout installer et lancer
renvoyer.py  renvoie au SI SIAO un appel déjà enregistré dans sessions/
```

---

<a id="miki-english"></a>

# Miki (English)

**Prototype voice assistant for 115**, the French emergency number for homeless people. Miki answers the calls that call handlers cannot take, gathers the caller's situation and sends a pre-file to SI SIAO, the call handlers' software, where a call handler calls back. The video above presents the project; this README explains the code.

## Current stack

Today, Miki answers the phone with **GPT-Live** (program 5): a single model listens and speaks at the same time, which gives the most natural conversation.

```
Caller ──☎──> Twilio ──audio──> Cloudflare tunnel ──> server (live/serveur.py) ──audio──> GPT-Live (OpenAI)
                 <──audio──                                     <──audio──
                                                        │
                                          end of call   ├──> case file (GPT-5.5)         → sessions/
                                                        └──> pre-file (gpt-oss on Groq)  → SI SIAO
```

A call goes through three stages:

1. **The phone.** Twilio holds the number. When someone calls, it streams the call audio (μ-law, 8 kHz) to the server, both ways.
2. **The conversation.** The server connects the call to GPT-Live (`gpt-live-1.1`, voice "brise") without re-encoding the audio. GPT-Live handles turn-taking, backchannels, interruptions and noise on its own. It follows the 115 instructions (`commun/roles.py`) and hands questions that need thinking to GPT-5.5 in the background, without interrupting the conversation.
3. **The file.** At the end of the call, GPT-5.5 writes the case file from the transcript (`sessions/`), and the pre-file is sent to SI SIAO, which puts it in the call handlers' queue.

| Component | Role | File | What it sees of the call |
|---|---|---|---|
| Twilio | Phone number, audio transport | `appel/twilio.py` | The audio and the caller's number |
| Cloudflare | Tunnel to the server | `appel/serveur.py` | The audio, in transit |
| GPT-Live, GPT-5.5 (OpenAI) | Conversation, case file | `live/serveur.py` | Everything: the voice and what is said |
| gpt-oss on Groq | SI SIAO pre-file | `cascade/sisiao.py` | The transcript |
| Server | Bridge, logs, recording | `live/serveur.py`, `commun/journal.py` | Everything (`sessions/`, never committed) |

### Why a Cloudflare tunnel

The server runs on a personal computer, which cannot be reached from the Internet: it has no public address (home router, mobile network), and incoming connections are blocked. At startup, the server launches `cloudflared`, which opens an **outgoing** connection to Cloudflare and receives a public address (`https://….trycloudflare.com`). Everything sent to that address comes back down to the server.

- The address changes at every launch: the Twilio number is rewired automatically.
- A secret token in the address prevents anyone else from connecting to the calls.
- The tunnel uses `http2` (TCP): mobile networks drop QUIC's UDP after a few seconds.
- Once the server is hosted on an always-on machine with a fixed address, the tunnel is no longer needed.

## Cascade architecture

The cascade (programs 2 and 4) splits the conversation into three components: an **ear** that transcribes, a **thinker** that answers, a **voice** that speaks. Turn-taking must be handled by our own code, but every component can be swapped: this is what makes a sovereign version possible.

```
Caller ──> Twilio ──> tunnel ──> server (appel/serveur.py)
                                      │
            Local listening: Silero (human voice?) + volume + Smart Turn (sentence finished?)
                                      │
            Ear: Deepgram nova-3 ──> text
                                      │
            Filter + judge (gpt-oss-20b): is it really the caller?
                                      │
            Thinker (gpt-oss-120b on Groq)  <── tracker note: already said, refused, missing
                                      │
            Voice: ElevenLabs (Lucie) ──> Twilio ──> caller
                                      │  end of call
            Case file (gpt-oss-120b) + SI SIAO pre-file
```

| Step | Technology | Role |
|---|---|---|
| Voice detection | Silero VAD + volume, **local** | Tells a human voice from noise (street, metro, TV) |
| End of turn | Smart Turn v3, **local** | Tells from intonation whether the sentence is finished |
| Ear | Deepgram nova-3 | Streams speech to text |
| Judge | gpt-oss-20b on Groq | Checks that what was heard comes from the caller, not from a TV or an announcement |
| Thinker | gpt-oss-120b on Groq (OpenAI fallback) | Leads the conversation; the voice starts with its first sentence |
| Tracker | gpt-oss-20b on Groq, in the background | Keeps track of what was given, refused or missing, so the thinker never asks twice |
| Voice | ElevenLabs (voice Lucie) | Gives Miki her voice |
| Case file | gpt-oss-120b on Groq (OpenAI fallback) | Writes the file at the end of the call; `null` for anything unknown |

The thinker, judge and tracker already accept OpenAI, Groq or **Mistral** (`--penseur`, `--juge`, `SUIVI` in `.env`).

Against noise and interruptions: only useful audio is sent for transcription; a filter ignores empty text, Miki's own echo and cut-off sentences; when the caller speaks, Miki's voice lowers and only stops if real words confirm the interruption; fixed sentences ("Sorry, could you repeat?") are pre-recorded.

## Programs

`bash lancer.sh` shows a menu:

| Choice | Program | Purpose |
|---|---|---|
| 5 | `live` | **Main program**: Miki on the phone with GPT-Live |
| 4 | `appel` | The cascade on the phone: the target architecture for a sovereign version |
| 2 | `cascade` | The same cascade, on the computer's or phone's microphone (no phone line) |
| 1 | `realtime` | **Comparison**: OpenAI Realtime, on the microphone, to compare voice and latency |
| 3 | `eleven` | **Comparison**: ElevenLabs Realtime, on the microphone (reuses program 1's code) |

## Moving to a sovereign architecture

A 115 call contains some of the most sensitive data there is: the identity and number of a vulnerable person, where they sleep, health (pregnancy, disability), children, sometimes violence. GDPR classifies it as special-category data (article 9), and storing health data in France requires an **HDS**-certified host. The natural customer is public: SI SIAO is run by the French State (DIHAL).

Yet all current components are American (Twilio, Cloudflare, OpenAI, Groq, Deepgram) or non-French (ElevenLabs). A real deployment must move to sovereign components. The cascade allows it one component at a time:

| Component | Today | Sovereign option | In the code |
|---|---|---|---|
| Ear | GPT-Live, or Deepgram (cascade) | **Gradium** (Paris) | To write: `cascade/stt_gradium.py`, modelled on `stt_deepgram.py` |
| Thinker, judge, tracker | GPT-Live and GPT-5.5, or Groq (cascade) | **Mistral** | Ready: `--penseur mistral --juge mistral`, `SUIVI=mistral` |
| Case file and pre-file | GPT-5.5, Groq | **Mistral** | To add in `cascade/fiche.py` (Groq and OpenAI only) |
| Voice | GPT-Live, or ElevenLabs (cascade) | **Gradium** | To write: `cascade/tts_gradium.py`, modelled on `tts_elevenlabs.py` |
| Phone | Twilio | A French carrier (SIP) | Contract and connection, then adapting `appel/` |
| Hosting | Personal computer + Cloudflare tunnel | HDS-certified host | Deployment; the tunnel goes away |

**Gradium** is a French company (spun out of the Kyutai lab) that provides both real-time speech-to-text and text-to-speech, in French, with end-of-sentence detection. With **Mistral** as the thinker, a Gradium → Mistral → Gradium cascade relies on only two French providers. Voice detection and end-of-turn detection already run locally.

What is mostly missing is API keys, to write and test the two Gradium components and the Mistral case file.

## SI SIAO connection

SI SIAO is the software used by 115 call handlers. The `SI-SIAO` repo contains a test copy of it (fictitious data), with a MIKI queue. If `SISIAO_URL` is set in `.env`:

- **at the end of each call**, `cascade/sisiao.py` analyses the transcript and sends the pre-file (`POST /api/miki/appels`): it immediately enters the call handlers' queue;
- **during the call** (cascade only), if the caller asks whether beds are available, the thinker asks SI SIAO (`POST /api/miki/places`) and answers without numbers or facility names;
- a call that SI SIAO did not accept (server stopped, SI SIAO down) is resent at the next startup; `renvoyer.py` resends a call by hand.

Without `MIKI_JETON`, SI SIAO only accepts calls from the same machine; with it, both sides must have the same value.

## Installation and launch

Requirements: Python 3, a Twilio account with a number, and the keys of the chosen program (OpenAI for program 5; Groq, Deepgram, ElevenLabs and OpenAI as fallback for the cascade). The full list is in `.env.example`.

```bash
bash lancer.sh        # first time: installs everything (venv, dependencies, models) and creates .env
                      # put your keys in .env (never in the code), then run it again
bash lancer.sh 5      # Miki on the phone (GPT-Live): leave it running, then call the Twilio number
bash lancer.sh 5 --appeler +336XXXXXXXX   # or Miki calls this number
```

On Mac, `pc/installer_mac.sh` installs everything (`brew install cloudflared` is also needed); on Android, `telephone/1_dans_termux.sh` then `telephone/2_installer.sh`. Cascade options:

```bash
--penseur groq|openai|mistral   # thinker (default groq)
--juge groq|openai|mistral      # judge (default groq)
--role 115|libre                # instructions (default 115)
--langue fr|en|multi            # spoken language (default fr)
--audio fichier:essai.wav       # test without a microphone: the file acts as the microphone
```

Each call creates a `sessions/<date>_<program>/` folder (never committed): `fiche.json` (the case file), `journal.txt` (everything that happened, to the millisecond), `session.json` (the conversation), `micro.wav` and `ia.wav`, and `sisiao.json` (what was sent to SI SIAO).

To restore the Twilio number's previous configuration: `.venv/bin/python -m appel.twilio --remettre`.

## Files

```
live/        program 5: Twilio ⇄ GPT-Live bridge (main program)
appel/       cascade phone server, Cloudflare tunnel, Twilio number wiring
cascade/     Deepgram ear, thinker, ElevenLabs voice, case file (fiche.py), SI SIAO link (sisiao.py)
commun/      listening, audio, filter, judge, voice print, conversation, instructions (roles.py), logs
realtime/    program 1: comparison with OpenAI Realtime
eleven/      program 3: comparison with ElevenLabs Realtime
pc/          Mac installation
telephone/   Android installation (Termux + Debian)
outils/      tester_ecoute.py: runs a WAV through listening and shows its decisions
lancer.sh    one command to install and launch everything
renvoyer.py  resends to SI SIAO a call already saved in sessions/
```
