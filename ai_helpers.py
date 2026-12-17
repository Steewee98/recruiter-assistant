"""
Helper per le chiamate all'API Anthropic Claude.
Contiene tutte le funzioni AI usate dai vari moduli dell'app.
"""

import anthropic
import os
import json
import re
import logging

# Model ID Claude Opus 4.7
# claude-sonnet-4-5 è stato ritirato il 30/11/2026: dal 1/12 ogni giro
# notturno si fermava con «l'AI non risponde» (errore 404 sul modello).
CLAUDE_MODEL = "claude-sonnet-5-5"

# Sonnet 5.5 ragiona prima di rispondere (thinking sempre acceso, non si spegne)
# e il ragionamento consuma lo stesso max_tokens della risposta: con 1500 token
# metà delle analisi uscivano troncate (JSON rotto, giro notturno interrotto) e
# i messaggi rigenerati da 400 token rischiavano di arrivare tagliati a metà.
# Si pagano solo i token usati davvero, quindi il tetto alto non costa di più.
MAX_TOKENS_MINIMO = 8000

logger = logging.getLogger(__name__)


def testo_risposta(risposta) -> str:
    """Il testo della risposta, unendo solo i blocchi di tipo «text».

    I modelli nuovi possono mettere prima un blocco di ragionamento (thinking)
    che non ha .text: leggere content[0].text alla cieca farebbe fallire
    l'analisi. Se non c'è testo restituisce stringa vuota (il chiamante la
    tratta come risposta non valida).
    """
    return "".join(getattr(b, "text", "") for b in (risposta.content or [])
                   if getattr(b, "type", "") == "text").strip()


# Chi firma i messaggi ai contatti. Dal 16/12/2026 (Stefano): i messaggi per i
# contatti di Salvatore suonavano da selezionatore («mi occupo di selezione»),
# ma lui è un area manager che guida una squadra, non un recruiter. Firdaous
# invece è davvero una recruiter: per lei le istruzioni restano quelle di prima.
# 16/12/2026 (Stefano): i messaggi di Salvatore devono sempre puntare al
# reclutamento e proporre una chiamata o un incontro, mai solo «restiamo in contatto».
VOCI_MITTENTE = {
    "Salvatore Sabia": (
        "Il messaggio lo scrive e lo firma Salvatore Sabia, area manager a Roma nella consulenza "
        "finanziaria, che guida una squadra di consulenti e vuole allargarla. Scrivi TUTTO in prima "
        "persona singolare, con i verbi coniugati su di lui («guido», «sto allargando», «vorrei»): "
        "mai frasi in terza persona su Salvatore. Si presenta con il suo nome («sono Salvatore Sabia») e "
        "dice che guida una squadra di consulenti finanziari a Roma: NON si presenta con il titolo "
        "(mai «sono area manager», «come area manager», «da area manager»). Scrive da manager che recluta per la propria "
        "squadra, NON da selezionatore o da agenzia. Lo scopo è sempre il reclutamento: dire che sta "
        "allargando la squadra e che ha pensato alla persona, poi chiudere SEMPRE con una proposta "
        "concreta e cortese, una breve chiamata (telefonica o video) come primo passo, mai un caffè o un incontro di persona come prima proposta, lasciando libera la persona "
        "(«se le fa piacere», «quando le è comodo»). Tono rispettoso e mai presuntuoso: non dare per "
        "scontato che la persona sia interessata o che debba conoscerlo («credo possa interessarle», "
        "«sono sicuro che», «non se ne pentirà»), non ripetere cifre o anni del suo percorso come "
        "argomento. Nemmeno troppo diretto: niente offerta secca di lavoro («le propongo di lavorare "
        "nella mia squadra», «vorrei accoglierla», «le scrivo per proporle») e niente richieste a "
        "tempo («dieci minuti», «a breve»): il messaggio apre una conversazione, come nell'esempio. "
        "Vietati i messaggi che chiedono solo il collegamento o un generico «confronto tra "
        "colleghi». Vietate le frasi da agenzia: «mi occupo di selezione», «seguo percorsi», «cerco "
        "profili», «posizione aperta», «confronto riservato». Non nominare la sua rete o la sua banca "
        "né quella della persona. Del lei, apertura «Buongiorno <nome>,», niente trattino lungo. "
        "Aggancia il messaggio a un elemento concreto del profilo (il ruolo, il tipo di clientela, "
        "il territorio), senza cifre, e varia attacco e chiusura: ogni persona riceve un messaggio "
        "scritto per lei. Messaggio breve, senza firma in fondo. Esempio approvato da Stefano "
        "(il tono giusto, da NON ricopiare parola per parola): «Buongiorno Francesco, sono "
        "Salvatore Sabia. Guido una squadra di consulenti finanziari a Roma e vorrei farla "
        "crescere con colleghi del mestiere, come lei. Se è disponibile, sarei lieto di "
        "fare una breve chiamata, nei tempi che preferisce.»"
    ),
}


def mittente_da_tipo(tipo_profilo: str) -> str:
    """Regola storica: profilo A = contatti di Salvatore, B = di Firdaous."""
    return "Salvatore Sabia" if tipo_profilo == "A" else "Firdaous Filahi"


def istruzioni_mittente(mittente: str) -> str:
    """Il blocco da aggiungere al prompt; vuoto se per quel mittente non serve."""
    voce = VOCI_MITTENTE.get((mittente or "").strip())
    return f"\nCHI FIRMA IL MESSAGGIO: {voce}\n\n" if voce else ""


_RIGA_CAMPO = re.compile(r'^(\s*"[\w]+"\s*:\s*")(.*)("\s*,?\s*)$')
_RIGA_ELEMENTO = re.compile(r'^(\s*")(.*)("\s*,?\s*)$')   # elemento di una lista


def ripara_json(testo: str) -> str:
    """Protegge le virgolette doppie finite dentro un valore di testo.

    Le risposte dell'analisi hanno un campo per riga: se dentro un messaggio
    l'AI scrive "così", il JSON si rompe. Qui, riga per riga, le virgolette
    interne al valore diventano \\" . Le righe che non sono «"campo": "testo"»
    restano come sono.
    """
    righe = []
    for riga in testo.splitlines():
        m = _RIGA_CAMPO.match(riga) or _RIGA_ELEMENTO.match(riga)
        if m:
            interno = re.sub(r'(?<!\\)"', r'\\"', m.group(2))
            riga = m.group(1) + interno + m.group(3)
        righe.append(riga)
    return "\n".join(righe)


def get_client():
    """Crea e restituisce il client Anthropic."""
    return anthropic.Anthropic(api_key=os.environ.get("ANTHROPIC_API_KEY"))


def messaggio_errore_ai(e: Exception) -> str:
    """
    Traduce un'eccezione dell'SDK Anthropic in un messaggio chiaro in italiano.
    Va usato ovunque l'errore venga mostrato all'utente, al posto del JSON grezzo.
    """
    testo = str(e).lower()
    # Credito esaurito (il caso più frequente)
    if "credit balance is too low" in testo or "plans & billing" in testo:
        return ("Credito API Anthropic esaurito. Ricarica su "
                "console.anthropic.com → Plans & Billing, poi riprova.")
    # Rate limit
    if isinstance(e, getattr(anthropic, "RateLimitError", ())) or "rate limit" in testo or "429" in testo:
        return "Troppe richieste in poco tempo (rate limit). Attendi qualche secondo e riprova."
    # Autenticazione / chiave non valida
    if isinstance(e, getattr(anthropic, "AuthenticationError", ())) or "authentication" in testo or "invalid x-api-key" in testo:
        return "Chiave API Anthropic non valida o mancante. Controlla ANTHROPIC_API_KEY."
    # Server Anthropic sovraccarichi
    if "overloaded" in testo or "529" in testo:
        return "I server Anthropic sono temporaneamente sovraccarichi. Riprova tra poco."
    # Fallback: messaggio generico ma senza JSON grezzo
    return "Errore durante l'analisi AI. Riprova; se persiste controlla credito e chiave API."


def clean_text(testo: str) -> str:
    """
    Sanitizza il testo prima di mandarlo all'API:
    - Forza encoding UTF-8 rimuovendo caratteri non validi
    - Normalizza spazi e a capo
    - Rimuove caratteri di controllo (eccetto \\n e \\t)
    """
    if not testo:
        return ""
    # Forza stringa Python, rimuovi caratteri non-UTF8
    if isinstance(testo, bytes):
        testo = testo.decode("utf-8", errors="ignore")
    # Rimuovi caratteri di controllo non stampabili (mantieni \n \t \r)
    testo = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", testo)
    # Normalizza spazi multipli e righe vuote eccessive
    testo = re.sub(r"\n{3,}", "\n\n", testo)
    testo = testo.strip()
    return testo


def _log_payload(funzione: str, payload: dict):
    """Logga il payload completo prima di ogni chiamata API."""
    logger.info(
        "[AI] %s → model=%s max_tokens=%s messages_count=%d first_content_preview=%s",
        funzione,
        payload.get("model"),
        payload.get("max_tokens"),
        len(payload.get("messages", [])),
        str(payload.get("messages", [{}])[0].get("content", ""))[:120],
    )


def _chiama_api(funzione: str, payload: dict):
    """
    Esegue la chiamata all'API Anthropic con logging completo.
    Lancia l'eccezione originale in caso di errore, dopo aver loggato il response body.
    """
    # Validazioni difensive
    assert isinstance(payload["model"], str), "model deve essere una stringa"
    assert isinstance(payload["max_tokens"], int), "max_tokens deve essere un intero"
    assert isinstance(payload["messages"], list) and len(payload["messages"]) > 0, \
        "messages deve essere una lista non vuota"
    for m in payload["messages"]:
        assert isinstance(m.get("role"), str), "ogni messaggio deve avere role stringa"
        assert isinstance(m.get("content"), str), "ogni messaggio deve avere content stringa"

    _log_payload(funzione, payload)

    payload = {**payload, "max_tokens": max(payload["max_tokens"], MAX_TOKENS_MINIMO)}
    client = get_client()
    try:
        risposta = client.messages.create(**payload)
        if getattr(risposta, "stop_reason", None) == "max_tokens":
            logger.warning("[AI] %s → risposta troncata a %s token", funzione, payload["max_tokens"])
        return risposta
    except anthropic.APIStatusError as e:
        logger.error(
            "[AI] %s → APIStatusError status=%s body=%s",
            funzione, e.status_code, e.response.text if hasattr(e, "response") else str(e),
            exc_info=True,
        )
        raise
    except anthropic.APIError as e:
        logger.error("[AI] %s → APIError: %s", funzione, str(e), exc_info=True)
        raise
    except Exception as e:
        logger.error("[AI] %s → %s: %s", funzione, type(e).__name__, str(e), exc_info=True)
        raise


def test_connessione_api() -> dict:
    """
    Chiama l'API con un payload minimale per verificare la connettività.
    Restituisce {"ok": True} oppure {"ok": False, "errore": "..."}.
    """
    payload = {
        "model": CLAUDE_MODEL,
        "max_tokens": 10,
        "messages": [{"role": "user", "content": "test"}],
    }
    try:
        _chiama_api("test_connessione_api", payload)
        logger.info("[AI] test_connessione_api → OK")
        return {"ok": True}
    except Exception as e:
        return {"ok": False, "errore": str(e)}


def analizza_profilo_linkedin(testo_profilo: str, tipo_profilo: str, impostazioni: dict = None,
                              mittente: str = None) -> dict:
    """
    Analizza un profilo LinkedIn e restituisce valutazione strutturata.
    tipo_profilo: 'A' = Senior, 'B' = Under 35
    """
    testo_profilo = clean_text(testo_profilo)

    if impostazioni:
        citta_target = (impostazioni.get('citta', '') or '').strip()
        vincolo_citta = (
            f" VINCOLO OBBLIGATORIO: il candidato deve provenire da {citta_target}. "
            f"Se il profilo NON è di {citta_target}, assegna punteggio 1 e segnalalo nell'analisi."
            if citta_target else ""
        )
        if tipo_profilo == "A":
            descrizione_profilo = (
                f"Profilo A (Senior): età tra {impostazioni.get('eta_min', 40)} e "
                f"{impostazioni.get('eta_max', 65)} anni, almeno "
                f"{impostazioni.get('anni_esperienza_min', 5)} anni di esperienza nel settore. "
                f"Settori di provenienza accettati: {impostazioni.get('settori', 'consulenza, bancario, finanziario')}. "
                f"Ruoli target: {impostazioni.get('ruoli_target', '')}. "
                f"Segnali positivi (favoriscono la valutazione): {impostazioni.get('keyword_positive', '')}. "
                f"Segnali negativi (penalizzano la valutazione): {impostazioni.get('keyword_negative', '')}."
                f"{vincolo_citta}"
            )
        else:
            descrizione_profilo = (
                f"Profilo B (Under 35): età tra {impostazioni.get('eta_min', 22)} e "
                f"{impostazioni.get('eta_max', 35)} anni, almeno "
                f"{impostazioni.get('anni_esperienza_min', 2)} anni di esperienza bancaria. "
                f"Istituti di provenienza preferiti: {impostazioni.get('istituti', 'banche, assicurazioni, SIM')}. "
                f"Ruoli target: {impostazioni.get('ruoli_target', '')}. "
                f"Segnali positivi (favoriscono la valutazione): {impostazioni.get('keyword_positive', '')}. "
                f"Segnali negativi (penalizzano la valutazione): {impostazioni.get('keyword_negative', '')}."
                f"{vincolo_citta}"
            )
        p_eta = impostazioni.get('peso_eta', 5)
        p_esp = impostazioni.get('peso_esperienza', 5)
        p_set = impostazioni.get('peso_settore', 5)
        p_ruo = impostazioni.get('peso_ruolo', 5)
        p_kw  = impostazioni.get('peso_keyword', 5)
        istr_punteggio = (
            f"\nPer il punteggio finale (1-10) usa questi pesi (scala 0-10, 0=ignora, 10=determinante):\n"
            f"- Eta nel range target: {p_eta}/10\n"
            f"- Anni di esperienza: {p_esp}/10\n"
            f"- Settore/istituto di provenienza: {p_set}/10\n"
            f"- Corrispondenza ruolo target: {p_ruo}/10\n"
            f"- Parole chiave positive/negative: {p_kw}/10"
        )
    else:
        if tipo_profilo == "A":
            descrizione_profilo = (
                "Profilo A: professionista senior tra 40 e 65 anni, "
                "con esperienza in consulenza, libero professionista o con P.IVA, "
                "orientato all'autonomia e alla gestione clienti."
            )
        else:
            descrizione_profilo = (
                "Profilo B: professionista under 35 con esperienza bancaria, "
                "orientato alla crescita professionale nel settore finanziario."
            )
        istr_punteggio = ""

    prompt = (
        "Sei un esperto recruiter nel settore della consulenza finanziaria e bancaria.\n"
        "Analizza il seguente profilo LinkedIn per valutarne la compatibilita con questo target:\n\n"
        f"{descrizione_profilo}{istr_punteggio}\n\n"
        f"{istruzioni_mittente(mittente or mittente_da_tipo(tipo_profilo))}"
        "PROFILO LINKEDIN:\n"
        f"{testo_profilo}\n\n"
        "Fornisci la tua analisi ESCLUSIVAMENTE nel seguente formato JSON valido, senza testo aggiuntivo. "
        "Dentro i testi non usare mai le virgolette doppie: per citare usa « ».\n"
        "{\n"
        '  "nome_contatto": "<nome e cognome della persona estratto dal testo, o null se non identificabile>",\n'
        '  "ruolo_attuale": "<ruolo/titolo professionale attuale estratto dal testo, o null>",\n'
        '  "azienda": "<nome dell\'azienda attuale estratto dal testo, o null>",\n'
        '  "anni_esperienza": <numero intero degli anni totali di esperienza professionale stimati dal testo, o null>,\n'
        '  "punteggio": <numero da 1 a 10>,\n'
        '  "analisi_percorso": "<analisi dettagliata del percorso professionale in 3-4 frasi>",\n'
        '  "spunti_contatto": [\n'
        '    "<spunto personalizzato 1 per il primo contatto>",\n'
        '    "<spunto personalizzato 2 per il primo contatto>",\n'
        '    "<spunto personalizzato 3 per il primo contatto>"\n'
        '  ],\n'
        '  "messaggio_outreach": "<bozza completa del messaggio di outreach personalizzato su LinkedIn, tono professionale ma umano, max 300 caratteri>"\n'
        "}"
    )

    payload = {
        "model":      CLAUDE_MODEL,
        "max_tokens": 1500,
        "messages":   [{"role": "user", "content": clean_text(prompt)}],
    }
    # Un JSON rotto (di solito una virgoletta doppia dentro un testo) capita di
    # rado ma, nel giro notturno, un'analisi fallita interrompe l'intero giro:
    # si riprova una volta sola, solo per quell'errore.
    for tentativo in (1, 2):
        try:
            risposta = _chiama_api("analizza_profilo_linkedin", payload)
            testo = testo_risposta(risposta)
            if testo.startswith("```"):
                testo = testo.split("```")[1]
                if testo.startswith("json"):
                    testo = testo[4:]
            try:
                return json.loads(testo)
            except json.JSONDecodeError:
                # Prima di spendere una seconda chiamata, prova a ripararlo
                return json.loads(ripara_json(testo))
        except json.JSONDecodeError as e:
            if tentativo == 1:
                logger.warning("[AI] analizza_profilo_linkedin: JSON non valido, riprovo una volta: %s", e)
                continue
            logger.error("[AI] analizza_profilo_linkedin fallita: %s", e)
            raise
        except Exception as e:
            logger.error("[AI] analizza_profilo_linkedin fallita: %s", e)
            raise


def analizza_profilo_arricchito(
    testo_profilo: str,
    tipo_profilo: str,
    dati_prx: dict,
    dati_base: dict,
    mittente: str = None,
) -> dict:
    """
    Seconda analisi Claude con dati Proxycurl arricchiti.
    Restituisce i campi predittivi aggiuntivi (punteggio_compatibilita,
    indice_mobilita, pattern_carriera, ecc.).
    In caso di errore restituisce un dict vuoto (il caller usa i dati base).
    """
    from proxycurl_helpers import estrai_testo_proxycurl

    testo_prx = estrai_testo_proxycurl(dati_prx)
    base_str = json.dumps(
        {k: dati_base.get(k) for k in ["punteggio", "analisi_percorso", "ruolo_attuale", "azienda", "anni_esperienza"]},
        ensure_ascii=False,
    )

    prompt = (
        "Sei un esperto recruiter nel settore della consulenza finanziaria e bancaria.\n"
        "Disponi di un'analisi base già effettuata e di dati arricchiti da Proxycurl.\n\n"
        f"ANALISI BASE:\n{base_str}\n\n"
        f"TESTO PROFILO:\n{clean_text(testo_profilo)[:1500]}\n\n"
        f"DATI ARRICCHITI PROXYCURL:\n{testo_prx}\n\n"
        f"{istruzioni_mittente(mittente or mittente_da_tipo(tipo_profilo))}"
        "Fornisci una valutazione predittiva completa ESCLUSIVAMENTE in questo formato JSON valido:\n"
        "{\n"
        '  "punteggio_finale": <1-10, aggiornato con tutti i dati>,\n'
        '  "punteggio_compatibilita": <1-10>,\n'
        '  "indice_mobilita": <1-10, probabilità di essere aperto a nuove opportunità>,\n'
        '  "punteggio_qualita_profilo": <1-10, completezza e cura del profilo LinkedIn>,\n'
        '  "pattern_carriera": "<stabile|dinamico|in_stallo|in_crescita|instabile>",\n'
        '  "momento_contatto": "<ora|6_mesi|1_anno|non_adatto>",\n'
        '  "motivazione_probabile": "<1-2 frasi su perché potrebbe essere interessato>",\n'
        '  "segnali_positivi": ["<segnale 1>", "<segnale 2>", "<segnale 3>"],\n'
        '  "segnali_negativi": ["<segnale 1>", "<segnale 2>"],\n'
        '  "rischi": ["<rischio 1>", "<rischio 2>"],\n'
        '  "analisi_attivita": "<analisi breve dell\'attività LinkedIn recente>",\n'
        '  "messaggio_personalizzato": "<bozza messaggio LinkedIn personalizzato, max 300 caratteri>",\n'
        '  "sintesi": "<sintesi del profilo e opportunità in 2-3 righe>"\n'
        "}"
    )

    payload = {
        "model": CLAUDE_MODEL,
        "max_tokens": 2000,
        "messages": [{"role": "user", "content": clean_text(prompt)}],
    }
    try:
        risposta = _chiama_api("analizza_profilo_arricchito", payload)
        testo = testo_risposta(risposta)
        if testo.startswith("```"):
            testo = testo.split("```")[1]
            if testo.startswith("json"):
                testo = testo[4:]
        result = json.loads(testo)
        # Usa punteggio_finale per sovrascrivere il punteggio base
        if "punteggio_finale" in result:
            result["punteggio"] = result["punteggio_finale"]
        return result
    except Exception as e:
        logger.error("[AI] analizza_profilo_arricchito fallita: %s", e)
        return {}


def analizza_profilo_linkedin_stream(
    testo_profilo: str,
    tipo_profilo: str,
    impostazioni: dict = None,
    linkedin_url: str = None,
    dati_proxycurl_cached: dict = None,
    punteggio_forzato: int = None,
    mittente: str = None,
):
    """
    Versione streaming di analizza_profilo_linkedin().
    Genera eventi SSE:
      - {"type":"chunk","text":"..."}        — testo grezzo in arrivo da Claude
      - {"type":"arricchimento_start"}       — Proxycurl in corso (solo se applicabile)
      - {"type":"done","risultato":{}}        — analisi completa, JSON parsato
      - {"type":"errore","messaggio":"..."}  — in caso di errore

    Se punteggio base >= 6 e linkedin_url disponibile:
      - Chiama Proxycurl (o usa cache se < 30 giorni)
      - Esegue seconda analisi Claude con dati arricchiti
    """
    print(f"=== ANALISI START: linkedin_url={linkedin_url} punteggio_forzato={punteggio_forzato} ===", flush=True)
    testo_profilo = clean_text(testo_profilo)

    # ── Punteggio forzato: salta analisi base e va direttamente all'arricchimento ──
    if punteggio_forzato is not None and punteggio_forzato >= 5:
        print(f"=== PUNTEGGIO FORZATO: {punteggio_forzato} — skip analisi base ===", flush=True)
        risultato = {
            "punteggio": punteggio_forzato,
            "analisi_percorso": "",
            "spunti_contatto": [],
            "messaggio_outreach": "",
            "arricchito": False,
        }
        if linkedin_url or dati_proxycurl_cached:
            yield f"data: {json.dumps({'type': 'arricchimento_start'}, ensure_ascii=False)}\n\n"
            try:
                from proxycurl_helpers import arricchisci_profilo, is_cache_valida
                dati_prx = None
                if dati_proxycurl_cached and is_cache_valida(dati_proxycurl_cached):
                    dati_prx = dati_proxycurl_cached
                    logger.info("[AI] Proxycurl (forzato): uso cache per %s", linkedin_url)
                elif linkedin_url:
                    print(f"=== ENRICHLAYER START: url={linkedin_url} ===", flush=True)
                    dati_prx = arricchisci_profilo(linkedin_url)
                    print(f"=== ENRICHLAYER DONE: campi={len(dati_prx) if dati_prx else 0} ===", flush=True)
                if dati_prx:
                    enriched = analizza_profilo_arricchito(testo_profilo, tipo_profilo, dati_prx, risultato, mittente)
                    if enriched:
                        risultato.update(enriched)
                        risultato["arricchito"] = True
                        yield f"data: {json.dumps({'type': '_proxycurl_data', 'dati': dati_prx}, ensure_ascii=False)}\n\n"
            except Exception as e_prx:
                logger.error("[AI] Errore arricchimento forzato: %s", e_prx)
                print(f"=== ENRICHLAYER ERROR (forzato): {e_prx} ===", flush=True)
        risultato.pop("dati_proxycurl", None)
        print(f"=== SSE DONE (forzato): arricchito={risultato.get('arricchito')} ===", flush=True)
        yield f"data: {json.dumps({'type': 'done', 'risultato': risultato}, ensure_ascii=False)}\n\n"
        return

    # Stessa logica di costruzione prompt di analizza_profilo_linkedin
    if impostazioni:
        if tipo_profilo == "A":
            descrizione_profilo = (
                f"Profilo A (Senior): età tra {impostazioni.get('eta_min', 40)} e "
                f"{impostazioni.get('eta_max', 65)} anni, almeno "
                f"{impostazioni.get('anni_esperienza_min', 5)} anni di esperienza nel settore. "
                f"Settori di provenienza accettati: {impostazioni.get('settori', 'consulenza, bancario, finanziario')}. "
                f"Ruoli target: {impostazioni.get('ruoli_target', '')}. "
                f"Segnali positivi: {impostazioni.get('keyword_positive', '')}. "
                f"Segnali negativi: {impostazioni.get('keyword_negative', '')}."
            )
        else:
            descrizione_profilo = (
                f"Profilo B (Under 35): età tra {impostazioni.get('eta_min', 22)} e "
                f"{impostazioni.get('eta_max', 35)} anni, almeno "
                f"{impostazioni.get('anni_esperienza_min', 2)} anni di esperienza bancaria. "
                f"Istituti di provenienza preferiti: {impostazioni.get('istituti', 'banche, assicurazioni, SIM')}. "
                f"Ruoli target: {impostazioni.get('ruoli_target', '')}. "
                f"Segnali positivi: {impostazioni.get('keyword_positive', '')}. "
                f"Segnali negativi: {impostazioni.get('keyword_negative', '')}."
            )
        p_eta = impostazioni.get('peso_eta', 5)
        p_esp = impostazioni.get('peso_esperienza', 5)
        p_set = impostazioni.get('peso_settore', 5)
        p_ruo = impostazioni.get('peso_ruolo', 5)
        p_kw  = impostazioni.get('peso_keyword', 5)
        istr_punteggio = (
            f"\nPer il punteggio finale (1-10) usa questi pesi (scala 0-10):\n"
            f"- Eta nel range target: {p_eta}/10\n"
            f"- Anni di esperienza: {p_esp}/10\n"
            f"- Settore/istituto di provenienza: {p_set}/10\n"
            f"- Corrispondenza ruolo target: {p_ruo}/10\n"
            f"- Parole chiave positive/negative: {p_kw}/10"
        )
    else:
        descrizione_profilo = (
            "Profilo A: professionista senior tra 40 e 65 anni, con esperienza in consulenza, "
            "libero professionista o con P.IVA, orientato all'autonomia e alla gestione clienti."
            if tipo_profilo == "A" else
            "Profilo B: professionista under 35 con esperienza bancaria, "
            "orientato alla crescita professionale nel settore finanziario."
        )
        istr_punteggio = ""

    prompt = (
        "Sei un esperto recruiter nel settore della consulenza finanziaria e bancaria.\n"
        "Analizza il seguente profilo LinkedIn per valutarne la compatibilita con questo target:\n\n"
        f"{descrizione_profilo}{istr_punteggio}\n\n"
        f"{istruzioni_mittente(mittente or mittente_da_tipo(tipo_profilo))}"
        "PROFILO LINKEDIN:\n"
        f"{testo_profilo}\n\n"
        "Fornisci la tua analisi ESCLUSIVAMENTE nel seguente formato JSON valido, senza testo aggiuntivo. "
        "Dentro i testi non usare mai le virgolette doppie: per citare usa « ».\n"
        "{\n"
        '  "nome_contatto": "<nome e cognome, o null>",\n'
        '  "ruolo_attuale": "<ruolo/titolo professionale attuale, o null>",\n'
        '  "azienda": "<nome azienda attuale, o null>",\n'
        '  "anni_esperienza": <numero intero o null>,\n'
        '  "punteggio": <numero da 1 a 10>,\n'
        '  "analisi_percorso": "<analisi dettagliata in 3-4 frasi>",\n'
        '  "spunti_contatto": ["<spunto 1>","<spunto 2>","<spunto 3>"],\n'
        '  "messaggio_outreach": "<bozza messaggio LinkedIn max 300 caratteri>"\n'
        "}"
    )

    payload = {
        "model":      CLAUDE_MODEL,
        "max_tokens": 1500,
        "messages":   [{"role": "user", "content": clean_text(prompt)}],
    }

    payload["max_tokens"] = max(payload["max_tokens"], MAX_TOKENS_MINIMO)
    client = get_client()
    testo_accumulato = ""

    try:
        with client.messages.stream(**payload) as stream:
            for chunk in stream.text_stream:
                testo_accumulato += chunk
                yield f"data: {json.dumps({'type': 'chunk', 'text': chunk}, ensure_ascii=False)}\n\n"

        # Stream completato — parse JSON finale
        testo_pulito = testo_accumulato.strip()
        if testo_pulito.startswith("```"):
            testo_pulito = testo_pulito.split("```")[1]
            if testo_pulito.startswith("json"):
                testo_pulito = testo_pulito[4:]
        risultato = json.loads(testo_pulito)

        # ── Arricchimento Proxycurl (solo se punteggio >= 6 e URL disponibile) ──
        risultato["arricchito"] = False
        punteggio_base = risultato.get("punteggio", 0) or 0
        print(f"=== PUNTEGGIO BASE: {punteggio_base} ===", flush=True)
        if punteggio_base >= 5 and (linkedin_url or dati_proxycurl_cached):
            yield f"data: {json.dumps({'type': 'arricchimento_start'}, ensure_ascii=False)}\n\n"
            try:
                from proxycurl_helpers import arricchisci_profilo, is_cache_valida
                dati_prx = None
                # Usa cache se valida
                if dati_proxycurl_cached and is_cache_valida(dati_proxycurl_cached):
                    dati_prx = dati_proxycurl_cached
                    logger.info("[AI] Proxycurl: uso cache per %s", linkedin_url)
                elif linkedin_url:
                    print(f"=== ENRICHLAYER START: url={linkedin_url} ===", flush=True)
                    dati_prx = arricchisci_profilo(linkedin_url)
                    print(f"=== ENRICHLAYER DONE: campi={len(dati_prx) if dati_prx else 0} ===", flush=True)
                else:
                    print(f"=== ENRICHLAYER SKIP: nessun linkedin_url disponibile ===", flush=True)

                if dati_prx:
                    enriched = analizza_profilo_arricchito(testo_profilo, tipo_profilo, dati_prx, risultato, mittente)
                    if enriched:
                        risultato.update(enriched)
                        risultato["arricchito"] = True
                        # Tieni dati_proxycurl separato: yield come evento interno
                        # (intercettato dal route, non inoltrato al browser)
                        yield f"data: {json.dumps({'type': '_proxycurl_data', 'dati': dati_prx}, ensure_ascii=False)}\n\n"
            except Exception as e_prx:
                logger.error("[AI] Errore arricchimento Proxycurl: %s", e_prx)
                print(f"=== ENRICHLAYER ERROR: {e_prx} ===", flush=True)
        else:
            print(f"=== ENRICHLAYER SKIP: punteggio={punteggio_base} linkedin_url={linkedin_url} ===", flush=True)

        # done event senza dati_proxycurl (evita payload > 20 KB che rompe JSON.parse nel browser)
        risultato.pop("dati_proxycurl", None)
        arricchito = risultato.get("arricchito", False)
        print(f"=== SSE DONE: arricchito={arricchito} campi={list(risultato.keys())} ===", flush=True)
        yield f"data: {json.dumps({'type': 'done', 'risultato': risultato}, ensure_ascii=False)}\n\n"

    except json.JSONDecodeError as e:
        logger.error("[AI] analizza_profilo_linkedin_stream — JSON parse fallito: %s | testo: %s", e, testo_accumulato[:200])
        yield f"data: {json.dumps({'type': 'errore', 'messaggio': 'Risposta AI non parsabile come JSON.'})}\n\n"
    except Exception as e:
        logger.error("[AI] analizza_profilo_linkedin_stream — errore: %s", e, exc_info=True)
        yield f"data: {json.dumps({'type': 'errore', 'messaggio': messaggio_errore_ai(e)})}\n\n"


def rigenera_messaggio_outreach(testo_profilo: str, messaggio_attuale: str, istruzioni: str = "",
                                mittente: str = "") -> str:
    """Rigenera il messaggio di outreach (nuova variante o riscritto con istruzioni)."""
    testo_profilo    = clean_text(testo_profilo)
    messaggio_attuale = clean_text(messaggio_attuale)
    istruzioni        = clean_text(istruzioni)

    if istruzioni:
        prompt = (
            "Sei un recruiter esperto. Riscrivi il seguente messaggio di outreach LinkedIn\n"
            f"seguendo queste istruzioni: {istruzioni}\n\n"
            f"{istruzioni_mittente(mittente)}"
            "MESSAGGIO ATTUALE:\n"
            f"{messaggio_attuale}\n\n"
            "PROFILO DEL CANDIDATO (contesto):\n"
            f"{testo_profilo[:500]}\n\n"
            "Riscrivi SOLO il testo del messaggio, senza intestazioni o spiegazioni. Max 300 caratteri."
        )
    else:
        prompt = (
            "Sei un recruiter esperto. Genera una NUOVA variante del messaggio di outreach LinkedIn\n"
            "per questo candidato. Deve essere diversa dalla versione precedente, mantenendo tono professionale e umano.\n\n"
            f"{istruzioni_mittente(mittente)}"
            "PROFILO DEL CANDIDATO:\n"
            f"{testo_profilo[:500]}\n\n"
            "VERSIONE PRECEDENTE (da cui differenziarti):\n"
            f"{messaggio_attuale}\n\n"
            "Scrivi SOLO il testo del nuovo messaggio, senza intestazioni o spiegazioni. Max 300 caratteri."
        )

    payload = {
        "model":      CLAUDE_MODEL,
        "max_tokens": 400,
        "messages":   [{"role": "user", "content": clean_text(prompt)}],
    }
    risposta = _chiama_api("rigenera_messaggio_outreach", payload)
    return testo_risposta(risposta)


def rigenera_messaggio_followup(candidato: dict, messaggio_attuale: str, istruzioni: str = "") -> str:
    """Rigenera o riscrive un messaggio di follow-up."""
    messaggio_attuale = clean_text(messaggio_attuale)
    istruzioni        = clean_text(istruzioni)

    contesto = (
        f"Candidato: {candidato.get('nome','')} {candidato.get('cognome','')}\n"
        f"Ruolo: {candidato.get('ruolo_attuale','N/D')}\n"
        f"Azienda: {candidato.get('azienda','N/D')}\n"
        f"Stato nel processo: {candidato.get('stato','N/D')}"
    )

    if istruzioni:
        prompt = (
            "Sei un recruiter esperto. Riscrivi questo messaggio di follow-up LinkedIn\n"
            f"seguendo queste istruzioni: {istruzioni}\n\n"
            f"{istruzioni_mittente(candidato.get('gestore'))}"
            "MESSAGGIO ATTUALE:\n"
            f"{messaggio_attuale}\n\n"
            "CONTESTO CANDIDATO:\n"
            f"{contesto}\n\n"
            "Scrivi SOLO il testo del messaggio, senza intestazioni. Max 300 caratteri."
        )
    else:
        prompt = (
            "Sei un recruiter esperto. Genera una NUOVA variante del messaggio di follow-up\n"
            "LinkedIn, diversa dalla precedente, per questo candidato.\n\n"
            f"{istruzioni_mittente(candidato.get('gestore'))}"
            "CONTESTO CANDIDATO:\n"
            f"{contesto}\n\n"
            "VERSIONE PRECEDENTE (da cui differenziarti):\n"
            f"{messaggio_attuale}\n\n"
            "Scrivi SOLO il testo del nuovo messaggio, senza intestazioni. Max 300 caratteri."
        )

    payload = {
        "model":      CLAUDE_MODEL,
        "max_tokens": 400,
        "messages":   [{"role": "user", "content": clean_text(prompt)}],
    }
    risposta = _chiama_api("rigenera_messaggio_followup", payload)
    return testo_risposta(risposta)


def genera_messaggio_followup(candidato: dict) -> str:
    """Genera un messaggio di follow-up personalizzato per un candidato."""
    prompt = (
        "Sei un recruiter esperto. Scrivi un breve messaggio di follow-up LinkedIn per questo candidato.\n\n"
        f"{istruzioni_mittente(candidato.get('gestore'))}"
        f"Candidato: {candidato['nome']} {candidato['cognome']}\n"
        f"Ruolo attuale: {candidato.get('ruolo_attuale', 'N/D')}\n"
        f"Azienda: {candidato.get('azienda', 'N/D')}\n"
        f"Stato nel processo: {candidato.get('stato', 'N/D')}\n"
        f"Note: {candidato.get('note', 'nessuna')}\n\n"
        "Scrivi SOLO il testo del messaggio, senza intestazioni o spiegazioni.\n"
        "Tono professionale e cordiale. Max 300 caratteri."
    )

    payload = {
        "model":      CLAUDE_MODEL,
        "max_tokens": 400,
        "messages":   [{"role": "user", "content": clean_text(prompt)}],
    }
    risposta = _chiama_api("genera_messaggio_followup", payload)
    return testo_risposta(risposta)


def genera_prompt_immagine(testo_post: str, tema: str, tono: str, prompt_custom: str = "") -> str:
    """Usa Claude per costruire un prompt ottimizzato per Pollinations/FLUX."""
    testo_post    = clean_text(testo_post)
    prompt_custom = clean_text(prompt_custom)
    istruzioni_custom = f"\nModifica richiesta dall'utente: {prompt_custom}" if prompt_custom else ""

    prompt = (
        "Sei un esperto di prompt engineering per generatori di immagini AI.\n"
        "Crea un prompt in inglese per generare un'immagine professionale da usare come visual su LinkedIn.\n\n"
        f"TEMA DEL POST: {tema}\n"
        f"TONO: {tono}\n"
        "TESTO DEL POST (riferimento):\n"
        f"{testo_post[:400]}{istruzioni_custom}\n\n"
        "Il prompt deve descrivere un'immagine:\n"
        "- Professionale, moderna, adatta a LinkedIn\n"
        "- Stile fotografico o illustrativo high-end\n"
        "- Colori prevalenti: blu scuro e azzurro professionale\n"
        "- NO testo nell'immagine\n"
        "- NO persone riconoscibili\n"
        "- Concettuale, evocativa del tema\n\n"
        "Rispondi SOLO con il prompt in inglese, max 200 caratteri, senza virgolette."
    )

    payload = {
        "model":      CLAUDE_MODEL,
        "max_tokens": 300,
        "messages":   [{"role": "user", "content": clean_text(prompt)}],
    }
    risposta = _chiama_api("genera_prompt_immagine", payload)
    return testo_risposta(risposta)


def modifica_variante_linkedin(testo_attuale: str, richiesta: str) -> str:
    """Modifica una variante di post LinkedIn secondo le istruzioni dell'utente."""
    testo_attuale = clean_text(testo_attuale)
    richiesta = clean_text(richiesta)

    prompt = (
        "Sei un esperto di content marketing LinkedIn nel settore del recruiting bancario.\n"
        "Riscrivi il seguente post LinkedIn applicando la modifica richiesta dall'utente.\n"
        "Mantieni lo stesso stile, tono e struttura a meno che la modifica non richieda diversamente.\n\n"
        f"POST ATTUALE:\n{testo_attuale}\n\n"
        f"MODIFICA RICHIESTA: {richiesta}\n\n"
        "Rispondi SOLO con il testo del post riscritto, senza spiegazioni o commenti."
    )

    payload = {
        "model":      CLAUDE_MODEL,
        "max_tokens": 1500,
        "messages":   [{"role": "user", "content": clean_text(prompt)}],
    }
    risposta = _chiama_api("modifica_variante_linkedin", payload)
    return testo_risposta(risposta)


def genera_contenuti_linkedin(tema: str, tono: str, profilo: str,
                               obiettivo: str = "", contesto: str = "") -> dict:
    """Genera 3 varianti di post LinkedIn con tono di voce personalizzato per profilo."""
    # Tono di voce distinto per ogni profilo
    profili_voce = {
        "Salvatore Sabia": (
            "Salvatore Sabia, Regional Manager Fideuram. "
            "Tono autorevole e riflessivo, con esperienza decennale nel settore finanziario. "
            "Parla di leadership, crescita professionale e visione strategica. "
            "Scrive come un leader che condivide la propria esperienza per ispirare."
        ),
        "Firdaous Filahi": (
            "Firdaous Filahi, recruiter specializzata nel settore bancario. "
            "Tono autentico e in evoluzione, ex bancaria ora recruiter. "
            "Parla la lingua di chi lavora in banca, con un tono da pari a pari. "
            "Scrive come qualcuno che capisce davvero il percorso dei professionisti bancari."
        ),
    }
    descrizioni_tono = {
        "relazionale": "caldo, empatico, che crea connessione e invita al dialogo",
        "professionale": "autorevole, preciso, basato su dati e risultati concreti",
        "diretto": "diretto e provocatorio, che sfida lo status quo e fa riflettere",
    }
    obiettivi_desc = {
        "attirare_candidati": "Attirare professionisti bancari verso nuove opportunita di carriera in Fideuram",
        "insight": "Condividere un'intuizione o riflessione sul settore bancario/finanziario",
        "caso_successo": "Raccontare un caso di successo concreto (senza nomi reali) nel recruiting bancario",
        "educare": "Educare il pubblico su un tema del settore finanziario o del recruiting",
        "autorevolezza": "Costruire autorevolezza e posizionamento come esperto del settore",
        "racconto": "Condividere un racconto personale o un'esperienza di vita professionale",
    }

    voce = profili_voce.get(profilo, profilo)
    desc_tono = descrizioni_tono.get(tono, tono)
    desc_obiettivo = obiettivi_desc.get(obiettivo, obiettivo) if obiettivo else ""

    prompt = (
        "Sei un esperto di content marketing LinkedIn nel settore del recruiting bancario "
        "e della consulenza finanziaria.\n\n"
        "Scrivi 3 varianti di post LinkedIn con queste caratteristiche:\n"
        f"- Autore (scrivi in prima persona): {voce}\n"
        f"- Obiettivo: {desc_obiettivo}\n"
        f"- Tema: {tema}\n"
        f"- Tono: {desc_tono}\n"
    )
    if contesto:
        prompt += f"- Contesto aggiuntivo: {contesto}\n"
    prompt += (
        "\nContesto di fondo: il progetto e Fideuram / recruiting bancario. "
        "Salvatore Sabia e Regional Manager e cerca di attrarre professionisti dalla banca. "
        "Firdaous Filahi e la recruiter che supporta il processo.\n\n"
        "Ogni post deve avere:\n"
        "1. Un HOOK d'apertura forte (prima riga che cattura l'attenzione)\n"
        "2. Un CORPO con il messaggio principale (usa paragrafi brevi, frasi d'impatto)\n"
        "3. Una CALL TO ACTION finale\n"
        "4. Massimo 3-5 hashtag pertinenti alla fine\n\n"
        "Lunghezza ideale: 800-1200 caratteri per variante.\n"
        "Le 3 varianti devono essere DIVERSE tra loro nello stile e nell'approccio.\n\n"
        "Fornisci il risultato ESCLUSIVAMENTE in questo formato JSON valido:\n"
        "{\n"
        '  "variante_1": "<testo completo del post 1, con a capo come \\n>",\n'
        '  "variante_2": "<testo completo del post 2, con a capo come \\n>",\n'
        '  "variante_3": "<testo completo del post 3, con a capo come \\n>"\n'
        "}"
    )

    payload = {
        "model":      CLAUDE_MODEL,
        "max_tokens": 3000,
        "messages":   [{"role": "user", "content": clean_text(prompt)}],
    }
    try:
        risposta = _chiama_api("genera_contenuti_linkedin", payload)
        testo = testo_risposta(risposta)
        if testo.startswith("```"):
            testo = testo.split("```")[1]
            if testo.startswith("json"):
                testo = testo[4:]
        return json.loads(testo)
    except Exception as e:
        logger.error("[AI] genera_contenuti_linkedin fallita: %s", e)
        raise


def interpreta_query_ricerca(query: str) -> dict:
    """
    Traduce una frase in linguaggio naturale ("private banker a Milano con esperienza
    in reti") nei parametri di ricerca strutturati usati da Apify.
    Ritorna sempre un dict con le chiavi previste (stringhe, eventualmente vuote).
    In caso di errore AI fa un fallback euristico mettendo l'intera query come ruolo.
    """
    query = clean_text(query or "").strip()
    fallback = {"ruolo": query, "citta": "", "azienda": "", "parole_chiave": "",
                "ruoli_correlati": [], "citta_vicine": []}
    if not query:
        return fallback

    prompt = (
        "Sei un assistente che trasforma una richiesta di ricerca candidati nel settore\n"
        "bancario/consulenza finanziaria in parametri strutturati per un motore di ricerca profili.\n\n"
        f"RICHIESTA: {query}\n\n"
        "Oltre ai parametri principali, proponi anche ALLARGAMENTI della ricerca:\n"
        "- ruoli_correlati: figure professionali affini/equivalenti a quella principale,\n"
        "  incluse varianti di seniority (senior/junior) e sinonimi italiano/inglese\n"
        "  (es. 'consulente finanziario' → 'consulente patrimoniale', 'private banker',\n"
        "  'promotore finanziario', 'wealth manager', 'financial advisor', 'senior financial advisor').\n"
        "  Da 3 a 6 titoli, dal più vicino al più lontano.\n"
        "- citta_vicine: città entro ~100 km da quella indicata (es. 'Roma' → 'Latina',\n"
        "  'Frosinone', 'Viterbo', 'Rieti'). Da 3 a 6 città. Vuoto se non è indicata alcuna città.\n\n"
        "Rispondi ESCLUSIVAMENTE con questo JSON valido:\n"
        "{\n"
        '  "ruolo": "<il ruolo/figura principale, es. Private Banker>",\n'
        '  "citta": "<città o area, vuoto se non indicata>",\n'
        '  "azienda": "<azienda/rete specifica, vuoto se non indicata>",\n'
        '  "parole_chiave": "<altre keyword rilevanti separate da spazio, vuoto se nessuna>",\n'
        '  "ruoli_correlati": ["<ruolo affine>", "..."],\n'
        '  "citta_vicine": ["<città entro ~100km>", "..."]\n'
        "}"
    )
    payload = {
        "model": CLAUDE_MODEL,
        "max_tokens": 500,
        "messages": [{"role": "user", "content": prompt}],
    }

    def _lista(val):
        """Normalizza il campo in lista di stringhe pulite (max 6)."""
        if isinstance(val, str):
            val = [v for v in val.split(",")]
        if not isinstance(val, list):
            return []
        out = []
        for v in val:
            s = str(v or "").strip()
            if s:
                out.append(s)
        return out[:6]

    try:
        risposta = _chiama_api("interpreta_query_ricerca", payload)
        testo = testo_risposta(risposta)
        if testo.startswith("```"):
            testo = testo.split("```")[1]
            if testo.startswith("json"):
                testo = testo[4:]
        d = json.loads(testo)
        return {
            "ruolo": (d.get("ruolo") or "").strip() or query,
            "citta": (d.get("citta") or "").strip(),
            "azienda": (d.get("azienda") or "").strip(),
            "parole_chiave": (d.get("parole_chiave") or "").strip(),
            "ruoli_correlati": _lista(d.get("ruoli_correlati")),
            "citta_vicine": _lista(d.get("citta_vicine")),
        }
    except Exception as e:
        logger.warning("[AI] interpreta_query_ricerca fallita, uso fallback: %s", e)
        return fallback


def triangola_profilo(candidato: dict, ocf: dict, riconoscimenti: dict) -> dict:
    """
    Triangolazione di un contatto: incrocia i dati LinkedIn già in nostro possesso con
    le verifiche esterne (albo OCF + riconoscimenti editoriali) per rispondere a due
    domande operative:
      1. "Ci piace più di quanto dica LinkedIn da solo?"  → preferenza_vs_linkedin
      2. "Come lo contattiamo?"                            → come_contattarlo

    Robustezza a cascata: `ocf` e `riconoscimenti` possono essere risultati vuoti/falliti
    (le fonti degradano con grazia); l'AI deve comunque produrre un dossier, dichiarando
    la confidenza in base a quante fonti hanno corroborato il dato.

    Ritorna un dict (dossier). In caso di errore AI solleva: il caller traduce con
    messaggio_errore_ai().
    """
    base = {
        "nome": candidato.get("nome", ""),
        "cognome": candidato.get("cognome", ""),
        "ruolo_attuale": candidato.get("ruolo_attuale", ""),
        "azienda": candidato.get("azienda", ""),
        "punteggio_linkedin": candidato.get("punteggio"),
        "analisi_linkedin": (candidato.get("analisi") or "")[:800],
    }

    prompt = (
        "Sei un head-hunter senior nel private banking e nella consulenza finanziaria in Italia.\n"
        "Devi TRIANGOLARE un contatto: hai già una valutazione basata su LinkedIn e due verifiche\n"
        "esterne (albo OCF e riconoscimenti di settore). Alcune verifiche possono essere assenti o\n"
        "non riuscite: in tal caso abbassa la confidenza, non inventare.\n\n"
        f"DATI DA LINKEDIN (già nostri):\n{json.dumps(base, ensure_ascii=False)}\n\n"
        f"VERIFICA ALBO OCF:\n{json.dumps(ocf, ensure_ascii=False)}\n\n"
        f"RICONOSCIMENTI DI SETTORE:\n{json.dumps(riconoscimenti, ensure_ascii=False)}\n\n"
        "Obiettivo: capire (1) se questo profilo ci piace PIÙ di quanto dica il solo LinkedIn,\n"
        "una volta incrociate le fonti, e (2) come conviene contattarlo.\n\n"
        "Rispondi ESCLUSIVAMENTE con questo JSON valido, senza testo attorno:\n"
        "{\n"
        '  "preferenza_vs_linkedin": <1-10, quanto sale/scende la nostra preferenza dopo la triangolazione>,\n'
        '  "motivazione_preferenza": "<1-2 frasi: cosa aggiungono OCF e riconoscimenti rispetto a LinkedIn>",\n'
        '  "priorita": "<alta|media|bassa>",\n'
        '  "confidenza_dati": <1-10, quanto le fonti si corroborano a vicenda>,\n'
        '  "coerenza_fonti": "<il ruolo/azienda dichiarato su LinkedIn è coerente con OCF? spiega>",\n'
        '  "riconoscimenti_rilevati": ["<eventuali premi/menzioni, o vuoto>"],\n'
        '  "sintesi_triangolazione": "<2-3 righe che uniscono le fonti in un giudizio unico>",\n'
        '  "come_contattarlo": {\n'
        '     "canale_consigliato": "<LinkedIn|Email|Telefono|Referral|Evento di settore>",\n'
        '     "approccio": "<come impostare il primo contatto, dato ciò che sappiamo>",\n'
        '     "bozza_messaggio": "<max 300 caratteri, personalizzato sui dati triangolati>"\n'
        "  },\n"
        '  "bandierine": ["<eventuali segnali di attenzione, o vuoto>"]\n'
        "}"
    )

    payload = {
        "model": CLAUDE_MODEL,
        "max_tokens": 1500,
        "messages": [{"role": "user", "content": clean_text(prompt)}],
    }
    risposta = _chiama_api("triangola_profilo", payload)
    testo = testo_risposta(risposta)
    if testo.startswith("```"):
        testo = testo.split("```")[1]
        if testo.startswith("json"):
            testo = testo[4:]
    return json.loads(testo)
