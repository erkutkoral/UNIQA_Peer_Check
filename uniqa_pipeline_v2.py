from __future__ import annotations

import argparse
import concurrent.futures as cf
import csv
import hashlib
import io
import json
import os
import random
import re
import sys
import threading
import time
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path

YEARS = ["fy2024", "fy2025"]
TOPICS = ["NATCAT", "INTEREST RATES", "INFLATION", "CAPITAL MARKETS", "REGULATION"]
ALL_CATEGORIES = TOPICS + ["OTHER"]
LEVEL_RANK = {"Q": 3, "E": 2, "M": 1, "": 0}
VALIDATION_VERSION = "validate-v3-2026-11"
TAGGING_VERSION = "tagging-v4-2026-11"

NAMES = {"uniqa": "UNIQA", "vig": "VIG", "allianz": "Allianz", "axa": "AXA", "generali": "Generali",
         "zurich": "Zurich", "talanx": "Talanx", "mapfre": "Mapfre", "helvetia": "Helvetia",
         "baloise": "Baloise", "helvetia_baloise": "Helvetia Baloise", "nn": "NN Group", "pzu": "PZU"}
ANALYSIS = {"helvetia": "Helvetia Baloise", "baloise": "Helvetia Baloise"}

ALIASES = {"nn_group": "nn", "nngroup": "nn", "helvetiabaloise": "helvetia_baloise", "helvetia_baloise_group":
           "helvetia_baloise", "vienna_insurance_group": "vig", "uniqa_group": "uniqa", "zurich_insurance": "zurich",
           "generali_group": "generali", "axa_group": "axa", "allianz_group": "allianz", "talanx_group": "talanx"}
           
EXCLUDED = {"fy2024": {"Helvetia Baloise": "excluded by team decision (FY2024 reports of Helvetia and Baloise)"}}
NA = "NaN"

TAXONOMY = {
    "NATCAT": ["Natural catastrophes", "NatCat", "Nat Cat", "Natural disasters", "Natural perils",
               "Extreme weather events", "Weather-related losses", "Weather-related damage",
               "Catastrophe claims", "Floods", "Storms", "Wildfires", "Earthquakes", "Secondary perils"],
    "INTEREST RATES": ["Interest rates", "Interest rate risk", "Policy rates", "Monetary policy", "Rate cuts",
                       "Rate hikes", "Monetary easing", "Monetary tightening", "Bond yields", "Yield curve",
                       "Reinvestment yields"],
    "INFLATION": ["Inflation", "Inflationary pressures", "Claims inflation", "Claims cost inflation",
                  "Social inflation", "Medical cost inflation", "Wage inflation", "Hyperinflation",
                  "Rising repair costs", "Cost pressures"],
    "CAPITAL MARKETS": ["Capital markets", "Financial markets", "Market volatility", "Equity markets",
                        "Bond markets", "Credit spreads", "Currency fluctuations", "FX volatility",
                        "Asset valuations"],
    "REGULATION": ["Regulatory changes", "Regulatory requirements", "Supervisory requirements", "Solvency II",
                   "IRRD", "DORA", "CSRD", "Retail Investment Strategy", "EU AI Act"],
}
COMPANY_SPECIFIC = [  # (peer id, category, term)
    ("talanx", "NATCAT", "Large loss burden"), ("talanx", "NATCAT", "Large loss budget"),
    ("pzu", "INTEREST RATES", "WIBOR"),
    ("nn", "REGULATION", "Dutch pension reform"), ("nn", "REGULATION", "Pension transition"),
]
TOPIC_DEFINITIONS = """- NATCAT: natural catastrophes, weather/climate-related losses, cat budgets, reinsurance for cat risk.
- INTEREST RATES: central-bank rates, yields, reinvestment rates, interest-rate sensitivity.
- INFLATION: general or claims inflation, cost/price indexation.
- CAPITAL MARKETS: equity, bond and credit markets, spreads, FX, volatility, asset valuations, investment result.
- REGULATION: rules that apply to insurers or financial firms (Solvency II, IFRS 17, EIOPA/national supervision, DORA, CSRD, IRRD, AI Act, pension reforms, insurance taxes)."""
SPECIAL_RULES = """- WIBOR (PZU): counts only if it concerns the insurance business or the group's investments/interest-rate environment; banking-segment lending/deposit statements (e.g. Bank Pekao, Alior Bank) do not count.
- Large loss burden/budget (Talanx): counts only if it refers to natural-peril / natural catastrophe losses.
- Dutch pension reform / pension transition (NN Group): REGULATION when it refers to the reform of the Dutch pension system (Wtp)."""

VALIDATION_PROMPT = f"""You check keyword matches found in European insurers' English annual reports.
The goal is to measure how much each insurer talks about its OPERATING ENVIRONMENT (a keyword match alone is not enough).
Each item has a category, the keyword and a snippet in which the match is marked like [[this]].

Category meanings:
{TOPIC_DEFINITIONS}

Decide for every item:
- "relevant": the passage is about the topic itself - its development, level or outlook, its effect on the insurer,
  the insurer's exposure, sensitivity, risk assessment, or what the insurer does about it.
  For REGULATION: rules or supervisory requirements that apply to the insurer, changes to them, or what they mean
  for the insurer (e.g. Solvency II ratio/requirements, preparing for DORA, CSRD reporting duties, IRRD).
- "not_relevant", any of:
  * a different meaning (product or company name, 'flood of requests', 'storm' as metaphor);
  * the term is only part of the NAME of a law, authority or institution used as a legal reference
    (e.g. 'in accordance with the Austrian Insurance Supervision Act', 'Financial Market Authority');
  * auditor's report / statutory boilerplate (independence, audit standards, responsibilities);
  * pure accounting or valuation methodology that only explains how a figure is calculated (e.g. how discount rates
    or yield curves are derived, impairment-test parameters) without saying anything about the topic's development
    or its effect on the insurer;
  * table of contents, heading, index, glossary or abbreviation list, list of entities or document names.
- "uncertain": the snippet is too short or garbled to decide.
Special rules:
{SPECIAL_RULES}
Return one result for EVERY id. reason: max 12 words, "" when relevant."""

SYNONYM_PROMPT = """You help build a keyword list for finding statements about one topic in European insurers' English annual reports.
You get the topic, its definition, the current keyword list and example passages from the reports.
Propose up to 20 ADDITIONAL search terms the reports use for the same concept: synonyms, alternative phrasings,
abbreviations, British/American spelling variants, and specific named phenomena typical for the topic.
Rules: 1-4 words per term; specific to the topic (never generic words such as 'risk', 'market', 'rates',
'climate', 'environment', 'losses'); do not repeat existing terms or their simple plurals; prefer terms that
actually appear in the example passages."""

TAGGING_PROMPT = f"""You tag passages from European insurers' annual reports for a peer dashboard on the operating environment.

Topics (use only these category values):
{TOPIC_DEFINITIONS}
- OTHER: other EXTERNAL environment factors only (GDP/economy, labour market, fiscal policy, trade/tariffs, geopolitics,
  energy prices, demographics, technology trends). Name it in other_label. Internal programmes, products, ESG ratings,
  stakeholder dialogue, lobbying or insurance-technical factors (mortality, lapses, renewals) are NOT "OTHER" -
  they get no statement.

Scope - tag only the external OPERATING ENVIRONMENT, the insurer's exposure to it, its effects and the insurer's response.
Never create a statement for:
- accounting or valuation methodology (effective interest method, how discount rates / yield curves are derived,
  IFRS 9/13/17 measurement, risk adjustment, coverage units, impairment-test parameters, fair value hierarchy inputs,
  hyperinflation accounting);
- the insurer's own financing transactions (bond issues, repurchases, coupons, Tier 2 eligibility), its own share price
  or share performance, its own solvency ratio or rating - unless the passage explains them by market conditions or by a
  regulatory change;
- governance, audit, remuneration and compliance boilerplate, or descriptions of supervisory authorities;
- ESG reporting details (emissions, ESG ratings, sustainable-investment targets) unless the content is itself one of the
  topics (physical climate risk / weather losses -> NATCAT; new or changed sustainability rules -> REGULATION).
The category must be what the statement is about: emissions are never INFLATION, a solvency ratio is never CAPITAL MARKETS,
rising costs are INFLATION only if the passage attributes them to inflation.

Rules:
- Output a statement for a topic ONLY if the passage actually discusses it. Never output a statement to say a topic is absent.
- At most one statement per category per passage. Merge related points.
- level: "Q" = gives a figure tied to the topic (a rate, inflation figure, loss amount, sensitivity, date of application
  of a rule ...); "E" = explicit view, direction, or named as a key driver; "M" = mentioned only.
  If you fill key_figure, level must be "Q". key_figure must be a figure about the topic itself, never about another topic.
- perspective: "market" = describes the general environment; "company" = the insurer's own exposure, impact, assumptions or actions.
- horizon: "past" = the reporting year or earlier; "outlook" = expectations for coming years.
- direction: increasing / stable / decreasing / none.
- impact, from the insurer's point of view: risk / opportunity / neutral.
- subtopic: 1-3 words, e.g. "Cat budget", "Reinsurance cost", "Claims inflation", "Solvency II review".
- key_figure: the figure tied to the topic in max 10 words (e.g. "NatCat budget EUR 150m"), else "".
- strategic_response: if the insurer states what it does about it (pricing, reinsurance, hedging, asset allocation ...), max 15 words, else "".
- paraphrase: max 25 words, in your own words; never copy whole sentences.
- other_label: short label for OTHER, else "".
- Tables, lists of numbers or headings only get no statements.
Special rules:
{SPECIAL_RULES}
Return one entry in "results" for EVERY passage id, with an empty "statements" list if nothing applies."""


def schema(name: str, item_props: dict, required: list[str], list_key: str = "results") -> dict:
    return {"type": "json_schema", "json_schema": {"name": name, "strict": True, "schema": {
        "type": "object", "additionalProperties": False, "required": [list_key],
        "properties": {list_key: {"type": "array", "items": {
            "type": "object", "additionalProperties": False, "required": required, "properties": item_props}}}}}}


VALIDATION_FORMAT = schema("match_checks", {
    "id": {"type": "string"},
    "verdict": {"type": "string", "enum": ["relevant", "not_relevant", "uncertain"]},
    "reason": {"type": "string"}}, ["id", "verdict", "reason"])
SYNONYM_FORMAT = schema("synonyms", {"term": {"type": "string"}, "why": {"type": "string"}},
                        ["term", "why"], list_key="terms")
STATEMENT_PROPS = {
    "category": {"type": "string", "enum": ALL_CATEGORIES}, "other_label": {"type": "string"},
    "subtopic": {"type": "string"}, "level": {"type": "string", "enum": ["Q", "E", "M"]},
    "perspective": {"type": "string", "enum": ["market", "company"]},
    "horizon": {"type": "string", "enum": ["past", "outlook"]},
    "direction": {"type": "string", "enum": ["increasing", "stable", "decreasing", "none"]},
    "impact": {"type": "string", "enum": ["risk", "opportunity", "neutral"]},
    "key_figure": {"type": "string"}, "strategic_response": {"type": "string"}, "paraphrase": {"type": "string"}}
TAGGING_FORMAT = schema("passage_tags", {
    "passage_id": {"type": "string"},
    "statements": {"type": "array", "items": {"type": "object", "additionalProperties": False,
                                              "required": list(STATEMENT_PROPS), "properties": STATEMENT_PROPS}}},
    ["passage_id", "statements"])

# Output columns (Power BI reads these)
DOC_COLS = ["document_id", "fiscal_year", "company", "analysis_company", "raw_blob", "text_blob", "pdf_source",
            "pages", "words", "low_text_pages", "words_per_page", "warning"]
KEYWORD_COLS = ["category", "keyword", "term_source", "company", "approved", "corpus_hits", "note"]
MATCH_COLS = ["match_id", "fiscal_year", "company", "analysis_company", "document_id", "page", "category", "keyword",
              "term_source", "matched_text", "snippet", "ai_verdict", "ai_reason"]
COUNT_COLS = ["fiscal_year", "analysis_company", "category", "keyword", "term_source", "count", "ai_validated_count",
              "ai_rejected_count", "ai_uncertain_count", "word_count", "per_10000_words", "ai_per_10000_words",
              "source_document_count", "ai_model_deployment", "ai_prompt_version"]
DOC_COUNT_COLS = ["fiscal_year", "company", "analysis_company", "document_id", "raw_blob", "text_blob"] + COUNT_COLS[2:]
CATEGORY_COLS = ["fiscal_year", "analysis_company", "category", "total_matches", "ai_validated_count",
                 "validated_taxonomy", "validated_company_specific", "validated_ai_synonym", "word_count",
                 "ai_per_10000_words", "keywords_found"]
STATEMENT_COLS = ["statement_id", "fiscal_year", "company", "analysis_company", "document_id", "raw_blob", "page",
                  "category", "other_label", "subtopic", "level", "perspective", "horizon", "direction", "impact",
                  "key_figure", "strategic_response", "paraphrase", "matched_keywords", "passage_id",
                  "ai_model_deployment", "ai_prompt_version",
                  "review_status", "review_level", "review_category", "review_comment", "reviewer"]
MATRIX_COLS = ["fiscal_year", "analysis_company", "category", "level", "level_rank", "level_source", "statements",
               "quantified_statements", "outlook_statements", "company_statements", "reviewed_statements",
               "approved_statements", "main_direction", "main_impact", "headline", "headline_key_figure",
               "headline_page", "headline_statement_id", "validated_keyword_mentions", "mentions_per_10000_words"]
KPI_COLS = ["fiscal_year", "companies", "statements_coded", "most_emphasised_topic", "most_emphasised_share_pct",
            "others_count", "reviewed_statements", "ai_human_agreement_pct", "ai_model_deployment", "ai_prompt_version"]


class AzureStorage:
    def __init__(self, account: str):
        from azure.identity import DefaultAzureCredential
        from azure.storage.blob import BlobServiceClient
        conn = os.getenv("AZURE_STORAGE_CONNECTION_STRING")
        self.svc = (BlobServiceClient.from_connection_string(conn) if conn else
                    BlobServiceClient(f"https://{account}.blob.core.windows.net", credential=DefaultAzureCredential()))
        self.label = f"Azure storage account '{account}'"

    def read(self, container, path):
        from azure.core.exceptions import ResourceNotFoundError
        try:
            return self.svc.get_blob_client(container, path).download_blob(max_concurrency=4).readall()
        except ResourceNotFoundError:
            return None

    def write(self, container, path, data: bytes):
        self.svc.get_blob_client(container, path).upload_blob(data, overwrite=True)

    def list(self, container, prefix):
        return sorted(b.name for b in self.svc.get_container_client(container).list_blobs(name_starts_with=prefix))

    def check_container(self, container):
        if not self.svc.get_container_client(container).exists():
            sys.exit(f"Container '{container}' not found - create it in the portal first (see guide, step 1).")


class LocalStorage:
    def __init__(self, root):
        self.root = Path(root)
        self.label = f"local folder '{self.root}'"

    def read(self, container, path):
        p = self.root / container / path
        return p.read_bytes() if p.is_file() else None

    def write(self, container, path, data: bytes):
        p = self.root / container / path
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)

    def list(self, container, prefix):
        base = self.root / container
        return sorted(str(p.relative_to(base)).replace("\\", "/") for p in base.rglob("*")
                      if p.is_file() and str(p.relative_to(base)).replace("\\", "/").startswith(prefix))

    def check_container(self, container):
        (self.root / container).mkdir(parents=True, exist_ok=True)


def decode(data: bytes) -> str:
    for enc in ("utf-8-sig", "cp1252"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            pass
    return data.decode("utf-8", errors="replace")


def read_csv(st, container, path):
    data = st.read(container, path)
    if data is None:
        return None
    text = decode(data)
    header = text.splitlines()[0] if text else ""
    delim = ";" if header.count(";") > header.count(",") else ","  # Excel (DE/AT) saves with ';'
    return [{(k or "").strip(): (v or "").strip() for k, v in r.items()}
            for r in csv.DictReader(io.StringIO(text), delimiter=delim)]


def write_csv(st, container, path, rows, cols):
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=cols, extrasaction="ignore")
    w.writeheader()
    w.writerows(rows)
    st.write(container, path, buf.getvalue().encode("utf-8-sig"))


class AI:
    def __init__(self, deployment: str, max_tokens: int):
        from openai import OpenAI
        endpoint = os.getenv("AZURE_OPENAI_ENDPOINT", "").rstrip("/")
        key = os.getenv("AZURE_OPENAI_API_KEY", "")
        if not endpoint or not key:
            sys.exit("Set AZURE_OPENAI_ENDPOINT and AZURE_OPENAI_API_KEY in .env")
        if not endpoint.endswith("/openai/v1"):
            endpoint += "/openai/v1"
        self.client = OpenAI(base_url=endpoint + "/", api_key=key, max_retries=8, timeout=240)
        self.deployment, self.max_tokens = deployment, max_tokens
        self.cache = Path(".cache_v2")
        self.cache.mkdir(exist_ok=True)
        self.used = 0
        self.lock = threading.Lock()

    def ask(self, system: str, user: str, fmt: dict, version: str) -> dict:
        key = hashlib.sha256(json.dumps([version, self.deployment, system, user]).encode()).hexdigest()[:32]
        f = self.cache / f"{key}.json"
        if f.exists():
            return json.loads(f.read_text(encoding="utf-8"))
        with self.lock:
            if self.used >= self.max_tokens:
                raise RuntimeError(f"token cap {self.max_tokens:,} reached - re-run to continue")
        r = self.client.chat.completions.create(
            model=self.deployment, response_format=fmt, reasoning_effort="minimal", max_completion_tokens=16000,
            messages=[{"role": "system", "content": system}, {"role": "user", "content": user}])
        with self.lock:
            self.used += r.usage.total_tokens if r.usage else 0
        if r.choices[0].finish_reason == "length":
            raise RuntimeError("answer cut off - use a smaller --batch-size")
        data = json.loads(r.choices[0].message.content or "{}")
        f.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        return data


def run_parallel(func, jobs, workers, label):
    """Run func(job) in parallel with a progress line; returns (results, failures)."""
    results, failures = [], []
    t0 = time.time()
    with cf.ThreadPoolExecutor(max_workers=workers) as pool:
        futs = {pool.submit(func, j): j for j in jobs}
        for n, fut in enumerate(cf.as_completed(futs), 1):
            try:
                results.append((futs[fut], fut.result()))
            except Exception as e:  # noqa: BLE001
                failures.append(f"{e}")
            if n % 5 == 0 or n == len(jobs):
                print(f"\r  {label}: {n}/{len(jobs)} done, {time.time() - t0:.0f}s", end="", flush=True)
    print()
    return results, failures


def fy_num(year):
    return year[2:]


def doc_meta(year, blob_name):
    """raw-v2/fy2025/uniqa_fy2025_ar.pdf -> metadata. Also accepts e.g. UNIQA_FY2025.pdf or nn_group_2025_ar.pdf."""
    name = blob_name.split("/")[-1].lower().replace("-", "_").replace(" ", "_")
    m = re.match(rf"^(?P<peer>[a-z_]+?)_(fy)?{fy_num(year)}(?!\d).*\.pdf$", name)
    if not m:
        return None
    peer = ALIASES.get(m.group("peer"), m.group("peer"))
    if peer not in NAMES:
        return {"unknown": blob_name}
    return {"document_id": f"{peer}_{year}", "fiscal_year": fy_num(year), "peer": peer,
            "company": NAMES[peer], "analysis_company": ANALYSIS.get(peer, NAMES[peer]),
            "raw_blob": blob_name, "text_blob": f"{year}/{peer}_{year}_ar.txt"}


def clean_text(t: str) -> str:
    t = unicodedata.normalize("NFKC", t).replace("\u00ad", "").replace("\u00a0", " ")
    t = re.sub(r"(\w)-\n(\w)", r"\1\2", t)        # re-join words split at line ends
    t = re.sub(r"[ \t]+", " ", t)
    return t


def pdf_to_pages(pdf: bytes) -> list[str]:
    import pymupdf
    pages = []
    with pymupdf.open(stream=pdf, filetype="pdf") as doc:
        for page in doc:
            blocks = [b[4] for b in page.get_text("blocks") if b[6] == 0 and b[4].strip()]
            pages.append(clean_text("\n\n".join(blocks)))
    return pages


def load_docs(st, cfg, year, only=None):
    rows = read_csv(st, cfg.output, f"{year}/documents.csv")
    if rows is None:
        sys.exit(f"output-v2/{year}/documents.csv not found - run 'parse' first.")
    rows = [r for r in rows if r.get("pdf_source") != "excluded"]
    if only:
        rows = [r for r in rows if r["document_id"].split("_fy")[0] in only or r["analysis_company"].lower() in only]
    return rows


def load_pages(st, cfg, doc) -> list[str]:
    data = st.read(cfg.text, doc["text_blob"])
    return decode(data).split("\f") if data else []


def variants(term: str) -> list[str]:
    if re.search(r"\b[A-Z]{2,}\b|\d", term):  # acronyms, 'Solvency II', 'EU AI Act'
        return [term]
    head, last = (term.rsplit(" ", 1) + [""])[:2] if " " in term else ("", term)
    sep = " " if head else ""
    forms = {last}
    lw = last.lower()
    if lw.endswith("sses") or re.search(r"(ch|sh|x)es$", lw):
        forms.add(last[:-2])
    elif lw.endswith("ies"):
        forms.add(last[:-3] + "y")
    elif lw.endswith("s") and not lw.endswith("ss") and len(lw) > 3:
        forms.add(last[:-1])
    elif lw.endswith("y") and not lw.endswith(("ay", "ey", "oy")):
        forms.add(last[:-1] + "ies")
    else:
        forms.add(last + "s")
    return sorted({f"{head}{sep}{f}" for f in forms}, key=len, reverse=True)


def term_pattern(term: str) -> str:
    out = []
    for tok in re.split(r"(\s+|-)", unicodedata.normalize("NFKC", term).strip()):
        if not tok:
            continue
        out.append(r"[\s\-]+" if tok.isspace() else r"[\s\-]*" if tok == "-" else re.escape(tok))
    pat = "".join(out)
    case_sensitive = bool(re.fullmatch(r"[A-Z]{3,6}", term))  # DORA, CSRD, IRRD, WIBOR ...
    return rf"\b{pat}\b" if case_sensitive else rf"(?i:\b{pat}\b)"


def default_keywords() -> list[dict]:
    rows = [{"category": c, "keyword": k, "term_source": "taxonomy", "company": "", "approved": "yes",
             "corpus_hits": "", "note": "from keyword docx"} for c, ks in TAXONOMY.items() for k in ks]
    rows += [{"category": c, "keyword": k, "term_source": "company_specific", "company": p, "approved": "yes",
              "corpus_hits": "", "note": f"only counted for {NAMES[p]}"} for p, c, k in COMPANY_SPECIFIC]
    return rows


def load_keywords(st, cfg) -> list[dict]:
    rows = read_csv(st, cfg.output, "keywords/keywords_final.csv")
    if rows is None:
        print("  (no keywords_final.csv yet - using the docx taxonomy only; run 'synonyms' to add synonyms)")
        rows = default_keywords()
    return [r for r in rows if r.get("approved", "yes").lower() in ("yes", "y", "1", "true")]


class Matcher:
    def __init__(self, keywords: list[dict]):
        self.meta = {}
        self.by_cat = defaultdict(list)
        for i, k in enumerate(keywords):
            for v in variants(k["keyword"]):
                self.by_cat[k["category"]].append((len(v), f"k{i}", term_pattern(v), k))
            self.meta[f"k{i}"] = k
        self.cache = {}

    def regex(self, category, peer):
        key = (category, peer)
        if key not in self.cache:
            parts = sorted((x for x in self.by_cat[category]
                            if not x[3]["company"] or x[3]["company"] == peer), key=lambda x: -x[0])
            seen, alts = set(), []
            for _, gid, pat, _k in parts:
                name = f"{gid}_{len(seen)}"
                seen.add(name)
                alts.append(f"(?P<{name}>{pat})")
            self.cache[key] = re.compile("|".join(alts)) if alts else None
        return self.cache[key]

    def find(self, text, category, peer):
        rx = self.regex(category, peer)
        if rx is None:
            return
        for m in rx.finditer(text):
            gid = m.lastgroup.rsplit("_", 1)[0]
            yield m, self.meta[gid]

    def keywords_for(self, peer):
        return [k for k in self.meta.values() if not k["company"] or k["company"] == peer]


def cmd_parse(st, cfg, args):
    st.check_container(cfg.text)
    st.check_container(cfg.output)
    for year in args.years:
        blobs = [b for b in st.list(cfg.raw, f"{year}/") if b.lower().endswith(".pdf")]
        metas = [doc_meta(year, b) for b in blobs]
        for b, m in zip(blobs, metas):
            if m is None or "unknown" in m:
                print(f"  ! skipped {b}: rename it like uniqa_{year}_ar.pdf "
                      f"(company names: {', '.join(sorted(NAMES))})")
        docs = [m for m in metas if m and "unknown" not in m]
        excluded = EXCLUDED.get(year, {})
        for d in docs:
            if d["analysis_company"] in excluded:
                print(f"  - {d['raw_blob']}: not used ({excluded[d['analysis_company']]})")
        docs = [d for d in docs if d["analysis_company"] not in excluded]
        dup = [k for k, n in Counter(d["document_id"] for d in docs).items() if n > 1]
        if dup:
            sys.exit(f"Two PDFs for the same company in {cfg.raw}/{year}/: {dup} - keep only one.")
        if args.only:
            docs = [d for d in docs if d["peer"] in args.only]
        print(f"\n{year}: {len(docs)} PDFs in {cfg.raw}/{year}/ will be used")

        def work(d):
            out_exists = st.read(cfg.text, d["text_blob"]) is not None
            if out_exists and not args.force:
                pages = decode(st.read(cfg.text, d["text_blob"])).split("\f")
                source = "existing text"
            else:
                pages = pdf_to_pages(st.read(cfg.raw, d["raw_blob"]))
                source = cfg.raw
                st.write(cfg.text, d["text_blob"], "\f".join(pages).encode("utf-8"))
            words = [len(p.split()) for p in pages]
            low = sum(w < 40 for w in words)
            total = sum(words)
            warn = []
            if total < 20000:
                warn.append("very little text - wrong document or scanned PDF")
            if pages and low / len(pages) > 0.3:
                warn.append(f"{low} pages with almost no text - possibly scanned")
            return {**d, "pdf_source": source, "pages": len(pages), "words": total, "low_text_pages": low,
                    "words_per_page": round(total / max(len(pages), 1)), "warning": "; ".join(warn)}

        results, failures = run_parallel(work, docs, min(args.workers, 4), f"parse {year}")
        rows = sorted((r for _, r in results), key=lambda r: r["document_id"])
        if args.only:  # keep the other documents' rows
            old = read_csv(st, cfg.output, f"{year}/documents.csv") or []
            done = {r["document_id"] for r in rows}
            rows = sorted([r for r in old if r["document_id"] not in done and r.get("pdf_source") != "excluded"]
                          + rows, key=lambda r: r["document_id"])
        for comp, why in excluded.items():
            rows.append({"document_id": f"{comp.lower().replace(' ', '_')}_{year}", "fiscal_year": fy_num(year),
                         "company": comp, "analysis_company": comp, "raw_blob": "", "text_blob": "",
                         "pdf_source": "excluded", "pages": NA, "words": NA, "low_text_pages": NA,
                         "words_per_page": NA, "warning": why})
        write_csv(st, cfg.output, f"{year}/documents.csv", rows, DOC_COLS)
        for r in rows:
            flag = f"  <-- {r['warning']}" if r.get("warning") else ""
            if r["pdf_source"] == "excluded":
                print(f"  {r['document_id']:<26}  NaN (excluded){flag}")
            else:
                print(f"  {r['document_id']:<26} {int(r['pages']):>4} pages {int(r['words']):>8,} words{flag}")
        for f in failures:
            print("  FAILED:", f)


def cmd_synonyms(st, cfg, args):
    if read_csv(st, cfg.output, "keywords/keywords_final.csv") is not None and not args.force:
        print("keywords_final.csv already exists (edit its 'approved' column, or use --force to rebuild).")
        return
    ai = AI(cfg.deployment, args.max_tokens)
    base = default_keywords()
    matcher = Matcher(base)
    texts, samples = [], defaultdict(list)
    for year in args.years:
        for d in load_docs(st, cfg, year):
            pages = load_pages(st, cfg, d)
            texts.append(("\n".join(pages), d["document_id"].split("_fy")[0]))
            for pi, page in enumerate(pages):
                for cat in TOPICS:
                    for m, _k in matcher.find(page, cat, d["document_id"].split("_fy")[0]):
                        w = page[max(0, m.start() - 500): m.end() + 500].split()
                        samples[cat].append(" ".join(w[1:-1][:110]))
                        break
    random.seed(7)
    proposals = []
    for cat in TOPICS:
        pick = random.sample(samples[cat], min(30, len(samples[cat])))
        existing = [k["keyword"] for k in base if k["category"] == cat]
        user = (f"Topic: {cat}\nDefinition:\n{TOPIC_DEFINITIONS}\n\nCurrent keywords: {', '.join(existing)}\n\n"
                "Example passages:\n" + "\n---\n".join(pick))
        data = ai.ask(SYNONYM_PROMPT, user, SYNONYM_FORMAT, "synonyms-v1")
        for t in data.get("terms", []):
            proposals.append((cat, t["term"].strip(), t.get("why", "")))
    existing_forms = {v.lower() for k in base for v in variants(k["keyword"])}
    stop = {"risk", "risks", "market", "markets", "rates", "rate", "climate", "environment", "losses", "regulation"}
    added = []
    for cat, term, why in proposals:
        if (not term or term.lower() in existing_forms or term.lower() in stop or len(term.split()) > 4
                or any(term.lower() == a["keyword"].lower() for a in added)):
            continue
        rx = re.compile("|".join(term_pattern(v) for v in variants(term)))
        hits = sum(len(rx.findall(t)) for t, _ in texts)
        if hits >= 2:
            added.append({"category": cat, "keyword": term, "term_source": "ai_synonym", "company": "",
                          "approved": "yes", "corpus_hits": hits, "note": why[:80]})
    rows = base + sorted(added, key=lambda r: (r["category"], -int(r["corpus_hits"])))
    write_csv(st, cfg.output, "keywords/keywords_final.csv", rows, KEYWORD_COLS)
    Path("keywords_final.csv").write_bytes(st.read(cfg.output, "keywords/keywords_final.csv"))
    print(f"{len(base)} docx keywords + {len(added)} AI synonyms found in the reports "
          f"-> output-v2/keywords/keywords_final.csv (copy: ./keywords_final.csv)")
    for a in added:
        print(f"  + {a['category']:<16} {a['keyword']:<32} {a['corpus_hits']:>4} hits")
    print("To drop a synonym: set approved=no, upload the file to output-v2/keywords/, then run 'count'.")


def cmd_count(st, cfg, args):
    ai = AI(cfg.deployment, args.max_tokens)
    keywords = load_keywords(st, cfg)
    matcher = Matcher(keywords)
    for year in args.years:
        docs = load_docs(st, cfg, year, args.only)
        matches = []
        for d in docs:
            peer = d["document_id"].split("_fy")[0]
            for pi, page in enumerate(load_pages(st, cfg, d)):
                for cat in TOPICS:
                    for m, k in matcher.find(page, cat, peer):
                        before = page[:m.start()].split()[-35:]
                        after = page[m.end():].split()[:35]
                        snippet = " ".join(before + [f"[[{m.group(0)}]]"] + after)
                        mid = hashlib.sha1(f"{d['document_id']}|{pi}|{m.start()}|{cat}".encode()).hexdigest()[:12]
                        matches.append({"match_id": mid, "fiscal_year": d["fiscal_year"], "company": d["company"],
                                        "analysis_company": d["analysis_company"], "document_id": d["document_id"],
                                        "page": pi + 1, "category": cat, "keyword": k["keyword"],
                                        "term_source": k["term_source"], "matched_text": m.group(0),
                                        "snippet": snippet})
        print(f"\n{year}: {len(matches):,} keyword matches in {len(docs)} documents -> AI context check")
        batches = [matches[i:i + args.batch_size * 3] for i in range(0, len(matches), args.batch_size * 3)]

        def check(batch):
            user = "\n\n".join(f"id: {m['match_id']}\ncategory: {m['category']}\nkeyword: {m['keyword']}\n"
                               f"snippet: {m['snippet']}" for m in batch)
            data = ai.ask(VALIDATION_PROMPT, user, VALIDATION_FORMAT, VALIDATION_VERSION)
            return {r["id"]: r for r in data.get("results", [])}

        results, failures = run_parallel(check, batches, args.workers, f"context check {year}")
        verdicts = {}
        for _, res in results:
            verdicts.update(res)
        if failures:
            print(f"  {len(failures)} requests failed (e.g. {failures[0]}). Re-run 'count' - finished work is cached.")
            return
        for m in matches:
            v = verdicts.get(m["match_id"], {"verdict": "uncertain", "reason": "no AI answer"})
            m["ai_verdict"], m["ai_reason"] = v["verdict"], v.get("reason", "")
        write_counts(st, cfg, year, docs, matches, matcher)
    print(f"\nTokens used in this run: {ai.used:,}")


def write_counts(st, cfg, year, docs, matches, matcher):
    tag = {"ai_model_deployment": cfg.deployment, "ai_prompt_version": VALIDATION_VERSION}
    words_doc = {d["document_id"]: int(d["words"]) for d in docs}
    words_co = defaultdict(int)
    ndocs = defaultdict(int)
    for d in docs:
        words_co[d["analysis_company"]] += int(d["words"])
        ndocs[d["analysis_company"]] += 1

    def agg(key_fields, groups_of, keyword_sets):
        acc = defaultdict(Counter)
        for m in matches:
            acc[tuple(m[f] for f in key_fields) + (m["category"], m["keyword"])][m["ai_verdict"]] += 1
        rows = []
        for grp, kws in keyword_sets.items():
            for k in kws:
                c = acc.get(grp + (k["category"], k["keyword"]), Counter())
                total = sum(c.values())
                wc = groups_of(grp)
                rows.append({**dict(zip(key_fields, grp)), "fiscal_year": fy_num(year), "category": k["category"],
                             "keyword": k["keyword"], "term_source": k["term_source"], "count": total,
                             "ai_validated_count": c["relevant"], "ai_rejected_count": c["not_relevant"],
                             "ai_uncertain_count": c["uncertain"], "word_count": wc,
                             "per_10000_words": round(total / wc * 1e4, 4) if wc else 0,
                             "ai_per_10000_words": round(c["relevant"] / wc * 1e4, 4) if wc else 0, **tag})
        return rows

    peer_of = {d["document_id"]: d["document_id"].split("_fy")[0] for d in docs}
    doc_sets = {(d["document_id"],): matcher.keywords_for(peer_of[d["document_id"]]) for d in docs}
    doc_rows = agg(["document_id"], lambda g: words_doc[g[0]], doc_sets)
    info = {d["document_id"]: d for d in docs}
    for r in doc_rows:
        d = info[r["document_id"]]
        r.update(company=d["company"], analysis_company=d["analysis_company"], raw_blob=d["raw_blob"],
                 text_blob=d["text_blob"], source_document_count=1)
    co_sets = defaultdict(dict)
    for d in docs:
        for k in matcher.keywords_for(peer_of[d["document_id"]]):
            co_sets[(d["analysis_company"],)][(k["category"], k["keyword"])] = k
    co_rows = agg(["analysis_company"], lambda g: words_co[g[0]], {g: list(v.values()) for g, v in co_sets.items()})
    for r in co_rows:
        r["source_document_count"] = ndocs[r["analysis_company"]]
    cat_rows = []
    for comp in sorted(words_co):
        for cat in TOPICS:
            ms = [m for m in matches if m["analysis_company"] == comp and m["category"] == cat]
            ok = [m for m in ms if m["ai_verdict"] == "relevant"]
            by_src = Counter(m["term_source"] for m in ok)
            cat_rows.append({"fiscal_year": fy_num(year), "analysis_company": comp, "category": cat,
                             "total_matches": len(ms), "ai_validated_count": len(ok),
                             "validated_taxonomy": by_src["taxonomy"],
                             "validated_company_specific": by_src["company_specific"],
                             "validated_ai_synonym": by_src["ai_synonym"], "word_count": words_co[comp],
                             "ai_per_10000_words": round(len(ok) / words_co[comp] * 1e4, 4) if words_co[comp] else 0,
                             "keywords_found": len({m["keyword"] for m in ok})})
    if not cfg.only:
        general = [k for k in matcher.meta.values() if not k["company"]]
        for comp in EXCLUDED.get(year, {}):
            co_rows += [{"fiscal_year": fy_num(year), "analysis_company": comp, "category": k["category"],
                         "keyword": k["keyword"], "term_source": k["term_source"], **{c: NA for c in (
                             "count", "ai_validated_count", "ai_rejected_count", "ai_uncertain_count", "word_count",
                             "per_10000_words", "ai_per_10000_words", "source_document_count")}, **tag}
                        for k in general]
            cat_rows += [{"fiscal_year": fy_num(year), "analysis_company": comp, "category": cat,
                          **{c: NA for c in CATEGORY_COLS[3:]}} for cat in TOPICS]
    suffix = "_test" if cfg.only else ""
    write_csv(st, cfg.output, f"{year}/keyword_matches{suffix}.csv", matches, MATCH_COLS)
    write_csv(st, cfg.output, f"{year}/document_keyword_counts{suffix}.csv", doc_rows, DOC_COUNT_COLS)
    write_csv(st, cfg.output, f"{year}/keyword_counts{suffix}.csv", co_rows, COUNT_COLS)
    write_csv(st, cfg.output, f"{year}/category_counts{suffix}.csv", cat_rows, CATEGORY_COLS)
    v = Counter(m["ai_verdict"] for m in matches)
    print(f"  {year}: {v['relevant']:,} relevant, {v['not_relevant']:,} not relevant, {v['uncertain']:,} uncertain "
          f"-> output-v2/{year}/keyword_counts{suffix}.csv, category_counts{suffix}.csv, keyword_matches{suffix}.csv")


def make_passages(pages, min_words=60, max_words=320):
    out = []
    for pi, page in enumerate(pages):
        buf = []
        blocks = [re.sub(r"\s+", " ", b).strip() for b in re.split(r"\n\s*\n", page)]
        for b in [x for x in blocks if x] + [None]:
            if b:
                buf.append(b)
            if buf and (b is None or sum(len(x.split()) for x in buf) >= min_words):
                toks = " ".join(buf).split()
                buf = []
                for i in range(0, len(toks), max_words):
                    chunk = toks[i:i + max_words]
                    alpha = sum(1 for t in chunk if re.search(r"[A-Za-z]{3,}", t))
                    if len(chunk) >= 25 and alpha / len(chunk) >= 0.6:
                        out.append({"page": pi + 1, "text": " ".join(chunk)})
    return out


NUMBER = re.compile(r"(\d[\d.,]*\s?(%|per ?cent|bps?|basis points|bn|billion|million|mn|m\b)|"
                    r"(EUR|€|CHF|PLN|USD|\$)\s?\d)", re.I)


def norm_hit(t):
    return re.sub(r"\s+", " ", t).strip().lower()


def load_valid_hits(st, cfg, year):
    rows = None
    if cfg.only:
        rows = read_csv(st, cfg.output, f"{year}/keyword_matches_test.csv")
    if rows is None:
        rows = read_csv(st, cfg.output, f"{year}/keyword_matches.csv")
    if rows is None:
        print(f"  ! no keyword_matches.csv for {year} - run 'count' first for better passage selection")
        return None
    return {(r["document_id"], int(r["page"]), r["category"], norm_hit(r["matched_text"]))
            for r in rows if r["ai_verdict"] == "relevant"}


def select_passages(passages, matcher, peer, year, top, valid=None, doc_id=None):
    fy = int(fy_num(year))
    fwd = re.compile(rf"\b(outlook|expect\w*|anticipat\w*|forecast\w*|going forward|coming years?|next year|"
                     rf"guidance|we plan|{fy + 1}|{fy + 2})\b", re.I)
    for p in passages:
        p["hits"] = {c: sorted({norm_hit(m.group(0)) for m, _ in matcher.find(p["text"], c, peer)
                                if valid is None or (doc_id, p["page"], c, norm_hit(m.group(0))) in valid})
                     for c in TOPICS}
        p["bonus"] = 2 * bool(NUMBER.search(p["text"])) + 2 * bool(fwd.search(p["text"])) + \
            bool(re.search(r"\b(we|our)\b", p["text"], re.I))
    chosen = {}
    for c in TOPICS:
        scored = sorted(((len(p["hits"][c]) * 2 + p["bonus"], -i, i) for i, p in enumerate(passages) if p["hits"][c]),
                        reverse=True)
        for *_, i in scored[:top]:
            chosen[i] = passages[i]
    return [chosen[i] for i in sorted(chosen)]


def cmd_tag(st, cfg, args):
    ai = AI(cfg.deployment, args.max_tokens)
    matcher = Matcher(load_keywords(st, cfg))
    for year in args.years:
        docs = load_docs(st, cfg, year, args.only)
        valid = load_valid_hits(st, cfg, year)
        jobs = []
        for d in docs:
            peer = d["document_id"].split("_fy")[0]
            picked = select_passages(make_passages(load_pages(st, cfg, d)), matcher, peer, year, args.top,
                                     valid, d["document_id"])
            for p in picked:
                p["hash"] = hashlib.sha1(p["text"].encode()).hexdigest()[:10]
            jobs += [(d, picked[i:i + args.batch_size]) for i in range(0, len(picked), args.batch_size)]
        print(f"\n{year}: {sum(len(b) for _, b in jobs):,} passages from {len(docs)} documents "
              f"in {len(jobs)} AI requests")

        def tag(job):
            d, batch = job
            ids = {f"p{i + 1}": p for i, p in enumerate(batch)}
            user = f"Company: {d['analysis_company']}\nFiscal year of the report: {d['fiscal_year']}\n\n" + "\n\n".join(
                f"[{pid}] (page {p['page']})\n{p['text']}" for pid, p in ids.items())
            data = ai.ask(TAGGING_PROMPT, user, TAGGING_FORMAT, TAGGING_VERSION)
            return [(ids[r["passage_id"]], s) for r in data.get("results", []) if r.get("passage_id") in ids
                    for s in r.get("statements", [])]

        results, failures = run_parallel(tag, jobs, args.workers, f"tagging {year}")
        if failures:
            print(f"  {len(failures)} requests failed (e.g. {failures[0]}). Re-run 'tag' - finished work is cached.")
            return
        statements, seen = [], set()
        for (d, _), found in results:
            best = {}
            for p, s in found:
                k = (p["hash"], s["category"], s["other_label"].lower() if s["category"] == "OTHER" else "")
                if k not in best or LEVEL_RANK[s["level"]] > LEVEL_RANK[best[k][1]["level"]]:
                    best[k] = (p, s)
            for p, s in best.values():
                if re.search(r"\d", s.get("key_figure", "")) and s["level"] != "Q":
                    s["level"] = "Q"
                sid = hashlib.sha1(f"{d['document_id']}|{p['hash']}|{s['category']}|{s['other_label']}"
                                   .encode()).hexdigest()[:12]
                n = 2
                while sid in seen:
                    sid = f"{sid[:12]}-{n}"
                    n += 1
                seen.add(sid)
                statements.append({**s, "statement_id": sid, "fiscal_year": d["fiscal_year"], "company": d["company"],
                                   "analysis_company": d["analysis_company"], "document_id": d["document_id"],
                                   "raw_blob": d["raw_blob"], "page": p["page"],
                                   "matched_keywords": "; ".join(h for hs in p["hits"].values() for h in hs),
                                   "passage_id": p["hash"], "ai_model_deployment": cfg.deployment,
                                   "ai_prompt_version": TAGGING_VERSION})
        statements.sort(key=lambda s: (s["analysis_company"], s["document_id"], int(s["page"]), s["category"]))
        suffix = "_test" if cfg.only else ""
        write_csv(st, cfg.output, f"{year}/statements_ai{suffix}.csv", statements, STATEMENT_COLS)
        print(f"  {len(statements):,} statements -> output-v2/{year}/statements_ai{suffix}.csv")
        build_matrix(st, cfg, year, statements, docs)
    print(f"\nTokens used in this run: {ai.used:,}")


def effective(s):
    if s.get("review_status", "").lower().startswith("reject"):
        return None
    e = dict(s)
    if s.get("review_level", "").upper() in ("Q", "E", "M"):
        e["level"] = s["review_level"].upper()
    rc = s.get("review_category", "").upper().strip()
    if rc in ALL_CATEGORIES:
        e["category"] = rc
    return e


def build_matrix(st, cfg, year, statements, docs):
    suffix = "_test" if cfg.only else ""
    cats = read_csv(st, cfg.output, f"{year}/category_counts{suffix}.csv") or []
    mentions = {(r["analysis_company"], r["category"]): r for r in cats}
    eff = [e for e in (effective(s) for s in statements) if e]
    cell = defaultdict(list)
    for s in eff:
        cell[(s["analysis_company"], s["category"])].append(s)

    def best_key(s):
        return (LEVEL_RANK.get(s["level"], 0), s.get("perspective") == "company", s.get("horizon") == "outlook",
                s.get("review_status", "").lower().startswith("approv"))

    rows = []
    for comp in sorted({d["analysis_company"] for d in docs}):
        for cat in TOPICS:
            c = cell.get((comp, cat), [])
            mrow = mentions.get((comp, cat), {})
            validated = int(float(mrow.get("ai_validated_count") or 0))
            if c:
                best = max(c, key=best_key)
                level, src = best["level"], "statements"
            elif validated > 0:
                best, level, src = None, "M", "keywords"
            else:
                best, level, src = None, "", "none"
            rows.append({
                "fiscal_year": fy_num(year), "analysis_company": comp, "category": cat, "level": level,
                "level_rank": LEVEL_RANK[level], "level_source": src, "statements": len(c),
                "quantified_statements": sum(s["level"] == "Q" for s in c),
                "outlook_statements": sum(s.get("horizon") == "outlook" for s in c),
                "company_statements": sum(s.get("perspective") == "company" for s in c),
                "reviewed_statements": sum(bool(s.get("review_status")) for s in c),
                "approved_statements": sum(s.get("review_status", "").lower().startswith("approv") for s in c),
                "main_direction": Counter(s["direction"] for s in c).most_common(1)[0][0] if c else "",
                "main_impact": Counter(s["impact"] for s in c).most_common(1)[0][0] if c else "",
                "headline": best["paraphrase"] if best else "", "headline_key_figure": best["key_figure"] if best else "",
                "headline_page": best["page"] if best else "", "headline_statement_id": best["statement_id"] if best else "",
                "validated_keyword_mentions": validated,
                "mentions_per_10000_words": mrow.get("ai_per_10000_words", ""),
            })
    share = {cat: 100 * sum(r["level"] in ("Q", "E") for r in rows if r["category"] == cat) /
             max(1, sum(r["category"] == cat for r in rows)) for cat in TOPICS}
    top = max(TOPICS, key=lambda c: share[c])
    if not cfg.only:
        for comp in EXCLUDED.get(year, {}):
            rows += [{"fiscal_year": fy_num(year), "analysis_company": comp, "category": cat, "level": NA,
                      "level_source": "excluded", **{c: NA for c in MATRIX_COLS if c not in (
                          "fiscal_year", "analysis_company", "category", "level", "level_source", "headline",
                          "headline_key_figure", "headline_page", "headline_statement_id")},
                      "headline": "", "headline_key_figure": "", "headline_page": "", "headline_statement_id": ""}
                     for cat in TOPICS]
    reviewed = [s for s in statements if s.get("review_status")]
    agree = sum(s["review_status"].lower().startswith("approv") for s in reviewed)
    kpi = {"fiscal_year": fy_num(year), "companies": len({r["analysis_company"] for r in rows
                                                          if r["level_source"] != "excluded"}),
           "statements_coded": sum(s["category"] in TOPICS for s in eff), "most_emphasised_topic": top,
           "most_emphasised_share_pct": round(share[top], 1), "others_count": sum(s["category"] == "OTHER" for s in eff),
           "reviewed_statements": len(reviewed),
           "ai_human_agreement_pct": round(100 * agree / len(reviewed), 1) if reviewed else "",
           "ai_model_deployment": cfg.deployment, "ai_prompt_version": TAGGING_VERSION}
    write_csv(st, cfg.output, f"{year}/peer_topic_matrix{suffix}.csv", rows, MATRIX_COLS)
    write_csv(st, cfg.output, f"{year}/dashboard_kpis{suffix}.csv", [kpi], KPI_COLS)
    print(f"  heatmap + KPIs -> output-v2/{year}/peer_topic_matrix{suffix}.csv, dashboard_kpis{suffix}.csv "
          f"(most emphasised: {top}, agreement: {kpi['ai_human_agreement_pct'] or 'no reviews yet'})")


def cmd_matrix(st, cfg, args):
    for year in args.years:
        reviewed = read_csv(st, cfg.output, f"{year}/statements_review.csv")
        statements = reviewed if reviewed is not None else read_csv(st, cfg.output, f"{year}/statements_ai.csv")
        if statements is None:
            print(f"{year}: no statements yet - run 'tag' first.")
            continue
        print(f"{year}: using {'statements_review.csv' if reviewed is not None else 'statements_ai.csv'} "
              f"({len(statements)} statements)")
        build_matrix(st, cfg, year, statements, load_docs(st, cfg, year))


def cmd_status(st, cfg, args):
    for year in args.years:
        print(f"\n{year}")
        pdfs = [b for b in st.list(cfg.raw, year + '/') if b.lower().endswith('.pdf')]
        print(f"  PDFs in {cfg.raw}: {len(pdfs)}  ({', '.join(b.split('/')[-1] for b in pdfs)})")
        for comp, why in EXCLUDED.get(year, {}).items():
            print(f"  excluded (NaN): {comp} - {why}")
        print(f"  text files:    {len(st.list(cfg.text, year + '/'))}")
        for f in ("documents", "keyword_counts", "category_counts", "statements_ai", "statements_review",
                  "peer_topic_matrix", "dashboard_kpis"):
            print(f"  {f + '.csv':<24} {'yes' if st.read(cfg.output, f'{year}/{f}.csv') is not None else '-'}")
    print(f"\n  keywords_final.csv: {'yes' if st.read(cfg.output, 'keywords/keywords_final.csv') else '-'}")


def main(argv=None):
    try:
        from dotenv import load_dotenv
        load_dotenv()
    except ImportError:
        pass
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=["parse", "synonyms", "count", "tag", "matrix", "all", "status"])
    ap.add_argument("--years", default=",".join(YEARS))
    ap.add_argument("--only", help="test run with some companies, e.g. uniqa,vig (results get a _test suffix)")
    ap.add_argument("--workers", type=int, default=6, help="parallel AI requests (default 6)")
    ap.add_argument("--batch-size", type=int, default=8, help="passages per tagging request (context check uses 3x)")
    ap.add_argument("--top", type=int, default=12, help="passages per document and topic for tagging (default 12)")
    ap.add_argument("--max-tokens", type=int, default=15_000_000, help="token cap per run (default 15M, ~EUR 10)")
    ap.add_argument("--force", action="store_true", help="redo parse / rebuild keyword list")
    ap.add_argument("--local", help="use a local folder instead of Azure (testing)")
    args = ap.parse_args(argv)
    args.years = [y.strip().lower() for y in args.years.split(",") if y.strip()]
    args.only = {x.strip().lower() for x in args.only.split(",")} if args.only else None

    cfg = argparse.Namespace(
        raw=os.getenv("RAW_CONTAINER", "raw-v2"), text=os.getenv("TEXT_CONTAINER", "text-v2"),
        output=os.getenv("OUTPUT_CONTAINER", "output-v2"),
        deployment=os.getenv("AZURE_OPENAI_DEPLOYMENT", "tagger-v2"), only=args.only)
    if args.local:
        st = LocalStorage(args.local)
    else:
        if not os.getenv("AZURE_STORAGE_ACCOUNT") and not os.getenv("AZURE_STORAGE_CONNECTION_STRING"):
            sys.exit("Set AZURE_STORAGE_ACCOUNT in .env and run 'az login'.")
        st = AzureStorage(os.getenv("AZURE_STORAGE_ACCOUNT", ""))
        for c in (cfg.raw, cfg.text, cfg.output):
            st.check_container(c)
    print(f"{st.label} | read: {cfg.raw} | write: {cfg.text}, {cfg.output} | model: {cfg.deployment} | "
          f"years: {', '.join(args.years)}{' | TEST: ' + ', '.join(sorted(args.only)) if args.only else ''}")
    t0 = time.time()
    steps = {"parse": [cmd_parse], "synonyms": [cmd_synonyms],
             "count": [cmd_count], "tag": [cmd_tag], "matrix": [cmd_matrix], "status": [cmd_status],
             "all": [cmd_parse, cmd_synonyms, cmd_count, cmd_tag]}[args.command]
    for step in steps:
        print(f"\n=== {step.__name__.replace('cmd_', '')} ===")
        step(st, cfg, args)
    print(f"\nDone in {(time.time() - t0) / 60:.1f} min.")


if __name__ == "__main__":
    main()
