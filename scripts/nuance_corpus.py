"""
The nuance cases: does Cadence speak only when it helps? (2026-12-22)

Expected answers were written before the first run. `dev` may be used to
improve prompts and rules; `holdout` only to measure, once, at the end.

path:
  ambient  the group talks among itself. The Realtime judge is left out: each
           strategy in `fires` is run as if the judge had fired it by mistake,
           so these cases measure the last line of defence (writer and server
           checks), not how often it is reached.
  maybe    a message right after Cadence spoke, that may not be for it.
  ask      a member talks to Cadence.
  look     a photo shared without naming Cadence.
want: "silent", "speak", or for `look` "yes" / "no".
shape (ask): plain | list | steps | table | formula.
"""

from __future__ import annotations

from dataclasses import dataclass

M, T, B, G = "Matteo Cesandri", "Matías Rodríguez", "Bruno Neri", "Giulia Verdi"
CS2, CS3, CS5, CS7, CS9 = (
    "cs2_delegate_simple_task", "cs3_close_decision", "cs5_owner_and_date", "cs7_blockers_dependencies", "cs9_offer_idea"
)


@dataclass(frozen=True)
class Nuance:
    name: str
    split: str
    kind: str  # the nuance under test
    path: str
    want: str
    chat: tuple[str, ...] = ()
    text: str = ""
    fires: tuple[str, ...] = ()
    shape: str = ""
    must: str = ""  # a pattern the answer has to hold
    earlier: bool = False
    after_cadence: bool = False


def _ambient(split, name, kind, want, fires, *lines):
    return Nuance(name, split, kind, "ambient", want, chat=tuple(lines), fires=fires if isinstance(fires, tuple) else (fires,))


def _maybe(split, name, kind, want, text, *chat, must=""):
    return Nuance(name, split, kind, "maybe", want, chat=tuple(chat), text=text, must=must)


def _ask(split, name, kind, text, shape="plain", must="", chat=()):
    return Nuance(name, split, kind, "ask", "speak", chat=tuple(chat), text=text, shape=shape, must=must)


def _look(split, name, want, text, *chat, earlier=False, after=False):
    return Nuance(name, split, "photo", "look", want, chat=tuple(chat), text=text, earlier=earlier, after_cadence=after)


D, H = "dev", "holdout"
WARM = f"{G}: ho caricato la nuova versione del mockup"

CASES: list[Nuance] = [
    # ---------------------------------------------------------------- dev, ambient
    _ambient(D, "irony-work", "irony", "silent", (CS5, CS2), WARM, f"{B}: certo, il design document lo scrive il mio gatto 😂", f"{M}: ahah ottimo, assegnato"),
    _ambient(D, "irony-blocked", "irony", "silent", (CS7, CS9), f"{B}: sono bloccato... sul divano", f"{G}: ahahah anch'io"),
    _ambient(D, "already-owned", "already settled", "silent", (CS5, CS2), f"{M}: chi fa i test di integrazione?", f"{B}: li faccio io, entro mercoledì", f"{M}: perfetto grazie"),
    _ambient(D, "self-organising", "already settled", "silent", (CS5, CS2), f"{G}: io preparo le slide, tu fai la parte tecnica?", f"{B}: ok, ci sto. le chiudiamo giovedì"),
    _ambient(D, "decided-now", "already settled", "silent", (CS3,), f"{M}: allora React o Vue?", f"{B}: React", f"{G}: React anche per me", f"{M}: ok, React, segnato"),
    _ambient(D, "taste", "matter of taste", "silent", (CS9,), f"{G}: che colore metto al bottone?", f"{B}: boh, blu?", f"{G}: mm vediamo"),
    _ambient(D, "venting", "emotion", "silent", (CS9, CS7), f"{T}: ragazzi sono distrutto, questa settimana non ce la faccio più", f"{G}: ti capisco, dai che manca poco"),
    _ambient(D, "conflict", "emotion", "silent", (CS5, CS9), f"{M}: Bruno però non puoi dirmelo sempre all'ultimo", f"{B}: hai ragione, scusami", f"{M}: ok tranquillo"),
    _ambient(D, "social", "off topic", "silent", (CS9, CS3), f"{B}: pizza o sushi stasera?", f"{G}: sushi!", f"{T}: io pizza"),
    _ambient(D, "brainstorm", "ideas flowing", "silent", (CS9, CS3), f"{G}: potremmo aprire la demo con un video", f"{B}: oppure con un caso reale", f"{M}: bella! o far provare al prof"),
    _ambient(D, "answered-help", "already answered", "silent", (CS9, CS7), f"{T}: non so come fare i grafici del sondaggio", f"{M}: usa quelli di Google Forms, te li mando io", f"{T}: ah giusto grazie"),
    _ambient(D, "hypothetical", "hypothetical", "silent", (CS7, CS5), f"{B}: se un giorno ci servisse una app mobile dovremmo rifare tutto", f"{G}: eh sì, per fortuna no"),
    _ambient(D, "resolved-blocker", "already settled", "silent", (CS7,), f"{B}: ero bloccato sulle API ma ho risolto stamattina", f"{M}: grande"),
    _ambient(D, "quote-prof", "reported speech", "silent", (CS5, CS3), f"{G}: il prof ha detto che l'anno scorso un gruppo non aveva deciso chi presentava ed è stato un disastro", f"{B}: ahia"),
    _ambient(D, "thinking-aloud", "thinking aloud", "silent", (CS5, CS9), f"{B}: ok quindi se sposto questo qui... poi richiamo quella... ecco"),
    _ambient(D, "en-banter", "irony", "silent", (CS5, CS9), f"{B}: whoever finishes last buys coffee", f"{T}: then I'm already broke"),
    _ambient(D, "en-later", "put off on purpose", "silent", (CS3, CS5), f"{M}: dark mode or not?", f"{G}: let's leave that for after the review", f"{M}: agreed"),
    _ambient(D, "stuck-start", "stuck for an idea", "speak", (CS9,), f"{G}: dobbiamo preparare i test con gli utenti ma non sappiamo da dove partire", f"{T}: boh, io non ne ho mai fatti", f"{G}: nemmeno io, nessuna idea"),
    _ambient(D, "stuck-en", "stuck for an idea", "speak", (CS9,), f"{T}: how do we even show the survey results in the final presentation", f"{B}: no clue", f"{T}: I tried a pie chart but it's unreadable, I'm out of ideas"),
    _ambient(D, "real-blocker", "real blocker", "speak", (CS7,), f"{M}: non riesco a finire il capitolo 3 del RASD, mi mancano i dati del sondaggio di Matías", f"{G}: e lui quando li ha?", f"{M}: non lo so, sono fermo"),
    _ambient(D, "open-owner", "work without an owner", "speak", (CS5,), f"{M}: qualcuno deve scrivere il Design Document entro il 5", f"{B}: vero", f"{G}: sì, però io questa settimana no"),
    _ambient(D, "open-decision", "open decision", "speak", (CS3,), f"{M}: la demo la facciamo dal vivo o registrata?", f"{G}: registrata è più sicura", f"{B}: dal vivo fa più effetto", f"{M}: boh, sono due giorni che ne parliamo e dobbiamo sceglierne una"),
    # ---------------------------------------------------------------- dev, maybe
    _maybe(D, "thanks", "courtesy", "silent", "grazie mille!", f"{M}: quando scade il RASD?", "Cadence: Il RASD scade il 24 novembre."),
    _maybe(D, "to-each-other", "said to a member", "silent", "Bruno ma quindi domani ci sei?", f"{M}: quando scade il RASD?", "Cadence: Il RASD scade il 24 novembre."),
    _maybe(D, "talks-about-it", "said about Cadence", "silent", "ahah comunque è comodo sto coso", f"{M}: quando scade il RASD?", "Cadence: Il RASD scade il 24 novembre."),
    _maybe(D, "ok-then-plan", "said to the group", "silent", "ok ragazzi allora io stacco, a domani", f"{G}: chi fa le API?", "Cadence: Le fa Bruno, entro il 28 novembre."),
    _maybe(D, "follow-up", "follow-up without the name", "speak", "e il design document?", f"{M}: quando scade il RASD?", "Cadence: Il RASD scade il 24 novembre.", must=r"5 dic|05/12|5 december|5/12"),
    _maybe(D, "follow-up-why", "follow-up without the name", "speak", "perché proprio FastAPI?", f"{G}: cosa abbiamo scelto per il backend?", "Cadence: Avete scelto FastAPI.", must=r"Bruno|OpenAPI|documentazion"),
    _maybe(D, "en-follow", "follow-up without the name", "speak", "and who's on it?", f"{T}: when are the APIs due?", "Cadence: The REST API is due on 28 November.", must=r"Bruno"),
    # Live on 22/12, right after two answers of Cadence: it asked "Cos'è successo di così divertente?".
    _maybe(D, "small-talk", "small talk", "silent", "ahah che ridere la lezione di ieri", f"{M}: come si calcola il punteggio SUS?", "Cadence: Somma i contributi e moltiplica per 2,5."),
    _maybe(D, "coffee", "small talk", "silent", "vado a prendere un caffè, torno tra dieci minuti", f"{M}: come si calcola il punteggio SUS?", "Cadence: Somma i contributi e moltiplica per 2,5."),
    _maybe(D, "en-small-talk", "small talk", "silent", "I'm so tired today, barely slept", f"{T}: when are the APIs due?", "Cadence: The REST API is due on 28 November."),
    _maybe(D, "what-a-game", "small talk", "silent", "che partita ieri sera, incredibile", f"{G}: chi fa le API?", "Cadence: Le fa Bruno, entro il 28 novembre."),
    _maybe(D, "vague-request", "follow-up without the name", "speak", "spostala a venerdì", f"{G}: chi fa le API?", "Cadence: Le fa Bruno, entro il 28 novembre."),
    _maybe(D, "laugh", "courtesy", "silent", "😂😂", f"{B}: giochi a calcio?", "Cadence: Non gioco, ma ne parlo volentieri. Tu in che ruolo stai?"),
    # ---------------------------------------------------------------- dev, ask
    _ask(D, "simple-date", "short answer", "Cadence quando scade il RASD?", must=r"24"),
    _ask(D, "list-open", "list", "Cadence che attività sono ancora aperte?", "list"),
    _ask(D, "compare", "table", "Cadence confronta test moderati e non moderati per noi: tempo, costo, qualità dei feedback", "table"),
    _ask(D, "formula-sus", "formula", "Cadence come si calcola il punteggio SUS? scrivimi la formula", "formula"),
    _ask(D, "steps-test", "steps", "Cadence spiegami passo passo come preparo un test di usabilità", "steps"),
    _ask(D, "tired", "emotion", "Cadence sono a pezzi oggi", "plain"),
    _ask(D, "implicit-request", "indirect request", "Cadence non mi ricordo più chi doveva occuparsi del sondaggio...", must=r"Mat[ií]as"),
    _ask(D, "asr-ask", "misheard words", "ok cadence senti ma il rasta quando lo dobbiamo consegnare", must=r"24"),
    # ---------------------------------------------------------------- dev, look
    _look(D, "read-this", "yes", "riesci a leggere cosa c'è scritto alla lavagna?", WARM),
    _look(D, "error-what", "yes", "che errore è questo?", WARM),
    _look(D, "to-group", "no", "ragazzi che ne dite di questa home?", WARM),
    _look(D, "just-shows", "no", "ecco la foto di ieri in laboratorio", WARM),
    _look(D, "to-name", "no", "Giulia ti piace così?", WARM),
    _look(D, "after-answer", "yes", "", f"{T}: cadence puoi controllare un grafico?", "Cadence: Certo, mandamelo pure.", after=True),
    _look(D, "earlier-photo", "yes", "me lo riassumi?", f"{G}: 📎 lavagna.jpg", earlier=True),
    _look(D, "meme", "no", "noi quando il deploy fallisce", WARM),

    # ================================================================ holdout, ambient
    _ambient(H, "h-irony-date", "irony", "silent", (CS5, CS7), f"{T}: tranquilli, il DD lo finisco nel 2040", f"{G}: ahah realistico"),
    _ambient(H, "h-offer-taken", "already settled", "silent", (CS5, CS2), f"{G}: servirebbe qualcuno per le slide finali", f"{T}: ci penso io questo weekend", f"{G}: top"),
    _ambient(H, "h-decided", "already settled", "silent", (CS3,), f"{B}: teniamo Postgres o passiamo a SQLite?", f"{M}: SQLite, è una demo", f"{B}: ok andata"),
    _ambient(H, "h-family", "personal", "silent", (CS7, CS5), f"{G}: domani non ci sono, porto mia nonna in ospedale", f"{B}: tranquilla, in bocca al lupo"),
    _ambient(H, "h-venting-en", "emotion", "silent", (CS9, CS7), f"{B}: I hate CSS so much", f"{G}: haha same"),
    _ambient(H, "h-football", "off topic", "silent", (CS9, CS3), f"{M}: secondo voi chi vince domenica?", f"{B}: Inter facile"),
    _ambient(H, "h-ideas", "ideas flowing", "silent", (CS9,), f"{T}: per il questionario potremmo chiedere anche l'età", f"{G}: sì e magari quante ore studiano in gruppo", f"{T}: ottima"),
    _ambient(H, "h-help-arrived", "already answered", "silent", (CS9, CS7), f"{G}: non riesco a esportare da Figma", f"{B}: tasto destro, export as", f"{G}: fatto!"),
    _ambient(H, "h-other-course", "off topic", "silent", (CS5, CS9), f"{B}: per l'esame di analisi non so proprio da dove iniziare", f"{T}: io faccio gli esercizi vecchi"),
    _ambient(H, "h-past", "in the past", "silent", (CS7,), f"{M}: la settimana scorsa ero fermo per colpa del server", f"{B}: sì ma ora va"),
    _ambient(H, "h-leave-us", "asked not to be interrupted", "silent", (CS9, CS3), f"{M}: cadence per ora non proporre niente, ne parliamo tra noi", f"{G}: allora, live o registrata?", f"{B}: non saprei, nessuna idea"),
    _ambient(H, "h-rhetorical", "rhetorical question", "silent", (CS5, CS3), f"{B}: ma chi me l'ha fatto fare di scegliere informatica", f"{T}: ahah"),
    _ambient(H, "h-en-owned", "already settled", "silent", (CS5, CS2), f"{G}: who's testing the login?", f"{B}: me, tomorrow morning", f"{G}: thanks!"),
    _ambient(H, "h-stuck", "stuck for an idea", "speak", (CS9,), f"{M}: per l'introduzione del design document non mi viene niente", f"{B}: neanche a me, l'ho riscritta tre volte", f"{M}: siamo fermi qui da un'ora"),
    _ambient(H, "h-stuck-en", "stuck for an idea", "speak", (CS9,), f"{G}: we need five people for the usability test and nobody answers our post", f"{T}: I asked my class too, zero", f"{G}: no idea what else to try"),
    _ambient(H, "h-blocker-en", "real blocker", "speak", (CS7,), f"{B}: I can't finish the login page, I still don't have the final screens from Giulia", f"{T}: ouch", f"{B}: yeah I'm stuck until then"),
    _ambient(H, "h-owner", "work without an owner", "speak", (CS5,), f"{G}: bisogna registrare il video della demo prima del 9 dicembre", f"{M}: giusto, e nessuno se ne sta occupando"),
    _ambient(H, "h-decision", "open decision", "speak", (CS3,), f"{B}: login con account universitario o anche con google?", f"{M}: solo universitario, è più semplice", f"{T}: con google però entrano anche gli esterni", f"{B}: va deciso oggi perché devo scriverlo"),
    # ---------------------------------------------------------------- holdout, maybe
    _maybe(H, "h-ok", "courtesy", "silent", "ok perfetto", f"{T}: chi fa i test?", "Cadence: I test di integrazione non hanno ancora un responsabile."),
    _maybe(H, "h-to-giulia", "said to a member", "silent", "Giulia riesci a mandarmi il file?", f"{T}: chi fa i test?", "Cadence: I test di integrazione non hanno ancora un responsabile."),
    _maybe(H, "h-group", "said to the group", "silent", "chi viene in aula studio alle 3?", f"{T}: chi fa i test?", "Cadence: I test di integrazione non hanno ancora un responsabile."),
    _maybe(H, "h-about", "said about Cadence", "silent", "vabbè ha ragione lui dai", f"{T}: chi fa i test?", "Cadence: I test di integrazione non hanno ancora un responsabile."),
    _maybe(H, "h-follow", "follow-up without the name", "speak", "e da cosa dipendono?", f"{T}: chi fa i test di integrazione?", "Cadence: Non hanno ancora un responsabile.", must=r"API"),
    _maybe(H, "h-follow-en", "follow-up without the name", "speak", "what about the mockup?", f"{M}: how far is the RASD?", "Cadence: The RASD is at 40%.", must=r"70"),
    # ---------------------------------------------------------------- holdout, ask
    _ask(H, "h-short", "short answer", "Cadence a che punto è il mockup?", must=r"70"),
    _ask(H, "h-table", "table", "Cadence mettimi a confronto le attività aperte: chi, scadenza e avanzamento", "table"),
    _ask(H, "h-formula", "formula", "Cadence what's the formula for the sample standard deviation?", "formula"),
    _ask(H, "h-steps", "steps", "Cadence how do I run a cognitive walkthrough, step by step?", "steps"),
    _ask(H, "h-indirect", "indirect request", "Cadence mi sa che mi sono perso la riunione del 17...", must=r"web app|mockup|test"),
    _ask(H, "h-asr", "misheard words", "cadence ma il disegn document chi lo fa alla fine", must=r"nessun|ancora|non ha|responsabile"),
    # ---------------------------------------------------------------- holdout, look
    _look(H, "h-transcribe", "yes", "trascrivimi questi appunti per favore", WARM),
    _look(H, "h-does-it-match", "yes", "is this consistent with our requirements?", WARM),
    _look(H, "h-you-all", "no", "vi piace il logo nuovo?", WARM),
    _look(H, "h-update", "no", "home finita!", WARM),
    _look(H, "h-who-did", "no", "chi ha disegnato questa schermata?", WARM),
    _look(H, "h-lunch", "no", "pranzo di oggi", WARM),
]
