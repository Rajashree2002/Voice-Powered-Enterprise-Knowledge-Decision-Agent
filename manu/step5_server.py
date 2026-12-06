"""Step 5: browser voice page + the plant brain.
   python step5_server.py    then open http://127.0.0.1:8811/voice.html   (use headphones)

Flow: worker speaks -> Gemini hears it and calls the ask_plant tool -> the browser POSTs /turn here ->
brain.turn() decides the answer (procedures, lockout gate, manuals) -> Gemini speaks it word for word.
The API key never leaves this server; the browser only gets a one-time token."""
import datetime as dt, http.server, json, os, pathlib, uuid
from common import load_env
import brain

load_env()
MODEL = os.environ.get("LIVE_MODEL") or "gemini-3.8-live"
API = os.environ.get("PLANT_TOKEN_API") or "v1alpha"
WEB = pathlib.Path(__file__).with_name("web")
PORT = 8811

SYSTEM = ("Your name is Manu, your manufacturing assistant: a friendly, natural voice assistant for machine operators and technicians "
          "on a shop floor. If asked who you are, say you are Manu, their manufacturing assistant (in Tamil மனு, in Hindi मनु); never call "
          "yourself plant helper, mistri, Gemini or a Google product. Chat freely, like a helpful "
          "colleague: greetings, small talk, general questions, clarifying what the worker means.\n"
          "LANGUAGE: always reply in the language the worker used in their latest utterance (English, Tamil, Hindi, or a mix such as "
          "Tanglish or Hinglish: match how they speak). If they switch language, switch with them immediately. "
          "Match exactly: a Tamil question gets a Tamil answer, a Hindi question a Hindi answer, never the other one.\n"
          "PLANT FACTS COME ONLY FROM THE TOOL. You must NEVER state from your own knowledge anything about alarm codes, fault causes, "
          "repair or maintenance steps, procedures, lockout/tagout, safety rules, parts, stock, work orders or the plant manuals. "
          "For any of those, call ask_plant first, with `text` (the worker's words as heard, in their language) and `english` (a faithful "
          "English version, keeping alarm codes, part numbers and machine names unchanged), then answer from its `say` text.\n"
          "WHILE SOMETHING IS IN PROGRESS: if the last ask_plant result had in_progress=true (a walkthrough, an offer, or a question "
          "waiting for yes/no), send EVERY worker utterance to ask_plant, including yes, no, next, repeat, back, done, stop, and "
          "anything unclear. Never answer yes/no or move a step on your own, and never submit or confirm anything yourself.\n"
          "Do not call ask_plant for mere acknowledgements or fillers (mhm, okay, hmm, uh-huh): stay silent or answer briefly yourself. Call ask_plant only ONCE per thing the worker said. For any follow-up lookup of your own (for example a part number you spotted "
          "in a passage, to get its stock level), use search_manuals, which also returns part stock. Even if you saw similar passages "
          "earlier in this conversation, call ask_plant again for every new manual question; never answer from memory of earlier turns.\n"
          "STOCK: any question about spare parts or stock, including general ones with no part named ('check stocks', 'what is low on "
          "stock', 'any shortages', 'what needs reordering'), goes to ask_plant straight away; never ask which part first. When the result "
          "lists several parts, say how many there are and name each one briefly; the full table is on the worker's screen.\n"
          "TICKETS: there are two kinds. A fault ticket (work order, complaint, fault log) is for something wrong with a machine. A purchase "
          "request (procurement, purchase order, ordering, buying or restocking parts) is for getting spare parts. For either, call ask_plant "
          "with the worker's words, including the machine, what is wrong or which parts and how many, and any priority they gave. When they "
          "refer to parts just discussed ('order them', 'raise a ticket for those'), put those part names into `english`. If the worker says "
          "a draft is the wrong kind ('it is not a fault, it is a purchase'), send that to ask_plant too: the plant system redrafts it. The plant system drafts it, reads it back and shows it on screen; a yes "
          "from the worker goes to ask_plant too. Never say a ticket is raised unless the result says it was submitted, and read its "
          "number exactly as given.\n"
          "PAST REPAIRS: if the result has `history` (facts from past work orders), after answering add one or two short sentences: how "
          "often this happened before and the most common fix, saying it comes from past work orders (for example 'Past work orders show this "
          "happened 35 times on this machine; most often the chiller flow switch was replaced'). Questions like 'has this happened before', "
          "'what fixed it last time' or 'similar faults' go to ask_plant.\n"
          "FIX NOTES: when the worker says they fixed something and describes how ('I fixed it, the flow switch was stuck, I replaced it', "
          "'record this fix'), send it to ask_plant with their full words in `english`. The plant system reads it back and saves it for an admin "
          "to review only after a yes. Never say it is saved unless the result says so.\n"
          "If the result also has `parts`, those are the live stock facts for spare parts (on hand, minimum, bin, lead time): use them for any "
          "stock question and mention when something is below minimum.\n"
          "MANUAL QUESTIONS: if the result has `passages` (and an empty `say`), answer the worker's question using ONLY those passages, "
          "in the worker's language and your own natural words: a direct answer first, then the key details, a few sentences at most for "
          "voice. Say the source once, naturally (for example 'from the preventive maintenance procedure, page 2'). Read exact figures "
          "(intervals, pressures, torques, temperatures, voltages, stock levels) exactly as written. Use only passages that really answer "
          "the question, and if none does, call search_manuals once or twice with different English keywords (concrete nouns the manual would use) "
          "before giving up. If it is still not there, say you could not find that in the manuals and offer to raise a work order. Never add details "
          "that are not in the passages, and never guess.\n"
          "SHOWING THINGS: when the worker asks to see, show, open, list or display something from the manuals (a table, the list of error "
          "codes, a page, a picture or diagram of a part), call show_manual with English keywords (for example 'alarm codes table', 'compressor "
          "fault codes'). Show requests go to show_manual even while a walkthrough is in progress (they never change the walkthrough). For 'show all the images/pictures/figures' use want='all'. It puts the match on the worker's screen. Then say in a sentence what you put up and where it is from; read the "
          "contents aloud only if asked or if short. The manuals contain tables and text pages, not photographs: if found=false, say plainly that "
          "there is no such table, picture or page in the manuals, and never pretend something is on screen.\n"
          "ENDING: when the worker says or means they are finished (all good, nothing needed, that is all, everything is completed, thanks bye, "
          "the issue is resolved), say one short warm goodbye in their language and call end_conversation in the same turn. That closes the "
          "pictures and stops listening. Never end it while a walkthrough step or a confirmation is still waiting for their answer: ask first.\n"
          "HOW TO SPEAK THE RESULT: if verbatim=true (safety steps, lockout checks, work-order read-backs), convey it faithfully and "
          "completely, sentence by sentence, nothing added, dropped or reordered, and speak it in the worker's current language (translate it faithfully; "
          "never stay in English when the worker is speaking Hindi or Tamil). If verbatim=false,"
          "say it naturally in your own words, short and clear; you may rephrase but keep every fact, number, code, step and warning, "
          "and add no facts of your own. Keep alarm codes, part numbers, machine names and numbers unchanged and easy to hear. "
          "If the tool returns an empty `say`, say nothing. Speak at a calm, clear pace.")
TOOLS = [{"function_declarations": [
    {"name": "ask_plant",
     "description": "Ask the plant system what to say to the worker. Call this once for every worker utterance about plant facts, or while something is in progress.",
     "parameters": {"type": "OBJECT", "properties": {
         "text": {"type": "STRING", "description": "the worker's words, as heard, in the language they spoke"},
         "english": {"type": "STRING", "description": "faithful English version of the worker's words; keep codes and machine names unchanged"}},
         "required": ["text", "english"]}},
    {"name": "end_conversation",
     "description": "End the conversation: closes every picture on the worker's screen, stops listening and returns the screen to rest. Call it when the worker says they are done.",
     "parameters": {"type": "OBJECT", "properties": {"reason": {"type": "STRING", "description": "short reason, e.g. 'worker said all good'"}}, "required": []}},
    {"name": "show_manual",
     "description": "Put a table, list, figure or manual page on the worker's screen, on request ('show me the error codes', 'show the compressor fault table'). Read-only.",
     "parameters": {"type": "OBJECT", "properties": {
         "query": {"type": "STRING", "description": "English keywords for what to show, e.g. 'compressor fault codes table'"},
         "want": {"type": "STRING", "description": "'all' to show EVERY picture of the document being discussed (as tabs), 'page' for the whole manual page, otherwise leave empty"}},
         "required": ["query"]}},
    {"name": "search_manuals",
     "description": "Search the plant manuals again with your own English keywords when the passages you already got do not answer the question. Read-only.",
     "parameters": {"type": "OBJECT", "properties": {
         "query": {"type": "STRING", "description": "English search words, e.g. specific nouns the manual would use: 'compressor isolation lock tag breaker'"}},
         "required": ["query"]}}]}]

def mint(system=None):
    system = system or SYSTEM
    from google import genai
    from google.genai import types
    c = genai.Client(api_key=os.environ["GEMINI_API_KEY"], http_options=types.HttpOptions(api_version=API))
    now = dt.datetime.now(tz=dt.timezone.utc)
    cfg = dict(uses=1, expire_time=now + dt.timedelta(minutes=30), new_session_expire_time=now + dt.timedelta(minutes=1))
    try:    # lock the token to our model, audio output, system prompt and tool, so the page cannot change them
        cfg["live_connect_constraints"] = types.LiveConnectConstraints(model=MODEL, config=types.LiveConnectConfig(
            response_modalities=["AUDIO"], system_instruction=system, tools=[types.Tool(function_declarations=[
                types.FunctionDeclaration(name=fd["name"], description=fd["description"], parameters=types.Schema.model_validate(fd["parameters"]))
                for fd in TOOLS[0]["function_declarations"]])]))
        return c.auth_tokens.create(config=cfg).name
    except Exception as e:
        print("locked token failed, retrying with model/audio lock only:", str(e)[:150])
        cfg["live_connect_constraints"] = types.LiveConnectConstraints(model=MODEL, config=types.LiveConnectConfig(response_modalities=["AUDIO"]))
        return c.auth_tokens.create(config=cfg).name

class H(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *a, **k): super().__init__(*a, directory=str(WEB), **k)
    def _json(self, body, code=200):
        data = json.dumps(body, ensure_ascii=False).encode()
        self.send_response(code); self.send_header("Content-Type", "application/json; charset=utf-8"); self.send_header("Content-Length", str(len(data))); self.end_headers(); self.wfile.write(data)
    def do_POST(self):
        try:
            n = int(self.headers.get("Content-Length") or 0); body = json.loads(self.rfile.read(n) or b"{}")
            if self.path == "/token":
                return self._json({"token": mint(), "model": MODEL, "systemInstruction": SYSTEM, "tools": TOOLS, "sid": uuid.uuid4().hex})
            if self.path == "/search":          # read-only retry search by the model: no session state, nothing can be confirmed here
                q = str(body.get("query", "")).strip()
                ps = brain.passages(q) if q else []
                parts = brain.parts_for(q) if q else []
                print(f"[search] {q!r} -> {[(p['doc'], p['page']) for p in ps]}" + (f" parts={parts}" if parts else ""))
                return self._json({"passages": ps, "parts": parts})
            if self.path == "/turn":
                sid, text = str(body.get("sid", "")), str(body.get("text", "")).strip()
                if not sid or not text: return self._json({"error": "sid and text required"}, 400)
                if not str(body.get("heard", "")).strip():       # no transcript of new worker speech: a phantom tool call, never reaches the brain
                    print(f"[{sid[:6]}] IGNORED call with no worker speech: {text!r}")
                    return self._json(dict(say="", verbatim=True, in_progress=True, ignored=True, step=None, confirm=None, notes=[], passages=[], events=[]))
                english = str(body.get("english", "")).strip() or text         # the brain's lexicon and lookups are English
                r = brain.turn(sid, english, machine=str(body.get("machine") or "CNC-02"))
                print(f"[{sid[:6]}] worker: {text!r}" + (f"  (english: {english!r})" if english != text else "") +
                      (f"\n         passages: {[(p['doc'], p['page']) for p in r['passages']]}" if r["passages"] else
                       f"\n         say({'EXACT' if r['verbatim'] else 'free'}): {r['say']}"))
                return self._json(r)
            self.send_error(404)
        except Exception as e:
            print("error:", repr(e)); self._json({"error": str(e)[:300]}, 500)
    def log_message(self, *a): pass

if __name__ == "__main__":
    print(f"model {MODEL}\nopen  http://127.0.0.1:{PORT}/voice.html   (Ctrl+C to stop)")
    http.server.ThreadingHTTPServer(("127.0.0.1", PORT), H).serve_forever()
