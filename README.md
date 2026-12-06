# UNIQA peer benchmarking: what insurers expect from their operating environment

A small AI-assisted pipeline and a Power BI dashboard. It reads the annual reports of UNIQA and ten European peers, finds what each insurer says about five operating-environment topics, and turns it into a heatmap, KPIs and searchable statements.

---

## In one minute (for everyone)

- **Question:** How strongly do UNIQA, VIG and their peers talk about NatCat, interest rates, inflation, capital markets and regulation, and do they put numbers on it?
- **Input:** English group annual reports for FY2024 and FY2025 (21 PDFs, about 4.5 million words).
- **What the AI does:** It finds the relevant passages, checks that each keyword hit is really about the topic, and writes short tagged statements: level, direction, risk or opportunity, and the company's response.
- **What humans do:** They pick the right reports, curate the keyword list, and review a sample of AI tags to measure AI-vs-human agreement (target ≥ 80%).
- **Output:** A one-page Power BI dashboard with a peer × topic heatmap (Q / E / M), KPI cards, coded statements and a "How UNIQA, VIG and peers respond" table.

## Scope

- **Companies (11):** UNIQA, VIG, Allianz, AXA, Generali, Zurich, Talanx, Mapfre, Helvetia Baloise, NN Group, PZU.
- **Years:** FY2024 and FY2025, one document type per company (the group annual report or management report).
- **Topics:** NatCat, Interest rates, Inflation, Capital markets, Regulation, plus an "Others" bucket for other external factors such as geopolitics, tariffs or GDP.
- **Left out on purpose:**
  - R+V, because its report is only available in German.
  - Helvetia Baloise FY2024, because the two companies reported separately before the merger. It appears as **NaN / n/a** everywhere.

## Tech stack

- **Cloud:** Azure for Students (region France Central).
- **Storage:** Azure Storage account (ADLS Gen2) with three containers:
  - `raw-v2`: corrected PDFs.
  - `text-v2`: extracted text.
  - `output-v2`: all CSV results.
- **AI model:** Azure AI Foundry, `gpt-5-mini` (deployment `tagger-v2`, Global Standard, up to 800K tokens/min). Every answer comes as strict JSON.
- **Code:** Python 3.11 in VS Code, using `pymupdf`, `openai`, `azure-identity`, `azure-storage-blob` and `python-dotenv`.
- **Sign-in:** Azure CLI (`az login`) for storage, and an API key in `.env` for the model.
- **Dashboard:** Power BI Desktop, connected to `output-v2` through the Azure Data Lake Storage Gen2 connector. The Power BI web version isn't enabled for our university tenant.
- **Diagram:** Excalidraw.

## Architecture

![Architecture diagram](docs/architecture.png)

- **Purple boxes** use `gpt-5-mini` in Azure AI Foundry; **green boxes** are the parsing step and the Power BI dashboard.
- The code pipeline (dashed frame) is a single script, `uniqa_pipeline_v2.py`, run from VS Code.
- Not shown: the human review sample, which goes back into `output-v2` via `python uniqa_pipeline_v2.py matrix`.

## How the pipeline works

| Step | What happens | Runtime (both years) | AI tokens |
|---|---|---|---|
| `parse` | Extracts text page by page, removes hyphenation and hidden characters, and flags short or scanned files | ~1 min | – |
| `synonyms` | The AI suggests extra terms per topic; only terms found at least twice in the reports are kept | ~4 min | small (5 requests) |
| `count` | Finds every keyword hit and has the AI judge each one in context, 24 hits per request | ~6 min | ~1.4 M |
| `tag` | Picks the best passages per company and topic and has the AI write tagged statements | ~4 min | ~0.5 M |
| `matrix` | Rebuilds the heatmap and KPIs after the human review | seconds | – |

- **Total compute:** about 15 minutes for 21 reports.
- **Cost:** our estimate is roughly €2–3 of student credits.
- Every AI answer is cached locally, so re-runs never pay twice, and a token cap stops a run before it gets expensive.

## Keyword taxonomy and AI synonyms

- **Starting point:** the team's keyword document, with 58 terms across the five topics. Examples are "Natural catastrophes", "Claims inflation", "Credit spreads", "Solvency II", "DORA" and "IRRD".
- **Company-specific terms** are counted only for their own company:
  - Talanx: "large loss burden / budget", natural perils only.
  - PZU: "WIBOR", insurance side only, not banking.
  - NN Group: "Dutch pension reform / pension transition".
- **Matching:** singular and plural, spaces and hyphens, and "NatCat / Nat Cat / Nat-Cat" all count. Short acronyms like DORA only match in capitals.
- **AI synonyms:** the model proposed **61** extra terms that really appear in the reports, for example hail, drought, windstorm, core inflation, credit markets and regulatory developments.
- **Final list:** **100 active keywords**, made up of 58 from the docx and 42 AI synonyms.

## What we changed after the first results

The first outputs were useful, but too generous. These are the decisions we made and what we removed.

### 1. Fixed the source documents
- **PZU FY2024** was the IFRS financial statements, not the management report (124,525 words). We replaced it with the Management Board's report (257,107 words).
- **Mapfre FY2025** was a short summary of about 1,500 words. We replaced it with the full consolidated annual accounts.
- The corrected PDFs went into a new container, `raw-v2`, so the original `raw` data stayed untouched.

### 2. Removed 19 AI synonyms (accounting or process words, not environment)
- **NatCat:** "1-in-200 year event", a Solvency II calibration that applies to any risk.
- **Interest rates:**
  - IFRS 17 and valuation terms: "Discount rates" (512 hits), "Discounting effect", "Illiquidity premium", "Forward rates", "Risk-free rates".
  - Banking: "Interest margin".
- **Capital markets:**
  - The insurer's own result lines: "investment result" (432 hits), "net capital gains".
  - Internal processes: "hedging programmes", "asset-liability management", "market risk exposures".
  - Terms that belong to interest rates: "interest rate curves", "reinvestment rates".
- **Regulation:** "regulatory capital", "regulatory compliance", "regulatory reporting", "reporting obligations", "sectoral requirements".
- The rows stay in `keywords_final.csv` with `approved = no` and a reason, so the decision is documented.

### 3. Made the AI context check stricter
- **Version 1** only asked whether the word had the right meaning, and **98%** of hits passed.
- **Version 2** also rejects:
  - law or authority names used as a legal reference ("Insurance Supervision Act", "Financial Market Authority");
  - auditor's report boilerplate;
  - pure accounting methodology (how discount rates are derived, impairment-test inputs);
  - tables of contents, indexes and entity lists.
- **Result:** 8,248 keyword hits, of which 6,346 were relevant, 1,860 not relevant (about 23%) and 42 uncertain (under 1%).
- **What it showed (test on UNIQA and VIG FY2025):** NatCat hits were 96% relevant and Regulation 84%. Inflation (56%), Capital markets (48%) and Interest rates (41%) were much lower, so raw keyword counts would overstate the financial topics.

### 4. Tightened the AI tagging
- Only passages whose keyword hit **passed the context check** are sent to tagging.
- The tagger may not tag:
  - accounting methodology;
  - the company's own bond deals, share price, rating or solvency ratio;
  - governance, audit or remuneration boilerplate;
  - ESG reporting details.
- **Category sanity:**
  - Emissions are never "Inflation", and a solvency ratio is never "Capital markets".
  - "Others" is for external factors only (economy, tariffs, geopolitics, energy, labour market).
- At most **one statement per passage and topic**, keeping the strongest one.
- Any statement that gives a figure about the topic is **Q**.
- **Result:** 596 statements per year. In the UNIQA/VIG test, the statement count fell from 123 to 103, and off-topic tags mostly disappeared.

### 5. Made the heatmap more informative
- At first almost every cell was "Q", because nearly every report quotes an ECB rate or an inflation figure.
- The new rule in Power BI:
  - **Q** means the company puts a number on its **own** exposure (for example "a 100bp rate rise would trigger goodwill impairment").
  - **E** means an explicit view, outlook or market figures.
  - **M** means mentioned only, and **–** means not discussed.
- Capital markets and interest rates are still mostly Q, because insurers have to publish sensitivities for them. Inflation and regulation are where the peers differ most.

## Human review (AI vs human agreement)

- The reviewer downloads `output-v2/<year>/statements_ai.csv` and reviews a random sample of about 100 statements per year.
- For each one they set `review_status` to **Approved**, **Changed** or **Rejected**, plus a corrected level or topic where needed.
- The file is saved as `statements_review.csv` in the same folder; then run `python uniqa_pipeline_v2.py matrix`.
- **Agreement = Approved ÷ reviewed.** The target is **≥ 80%**, and the dashboard shows "Pending review" until the file exists.

## Run it yourself

```bash
pip install pymupdf openai azure-identity azure-storage-blob python-dotenv
az login
python uniqa_pipeline_v2.py status          # what exists already
python uniqa_pipeline_v2.py parse           # PDF -> text
python uniqa_pipeline_v2.py synonyms        # AI keyword suggestions
python drop_keywords.py                     # switch off the 19 rejected synonyms
python uniqa_pipeline_v2.py count --workers 16
python uniqa_pipeline_v2.py tag --workers 16
python uniqa_pipeline_v2.py matrix          # after the human review
```

- **Test first** with two companies: `--only uniqa,vig`. Results then get a `_test` suffix and don't overwrite anything.
- **Settings** live in `.env`: `AZURE_STORAGE_ACCOUNT`, `AZURE_OPENAI_ENDPOINT`, `AZURE_OPENAI_API_KEY`, `AZURE_OPENAI_DEPLOYMENT`, `RAW_CONTAINER`, `TEXT_CONTAINER`, `OUTPUT_CONTAINER`.
- **Never commit `.env`**, the PDFs or the `.cache_v2/` folder (they're all listed in `.gitignore`).

## Output files (`output-v2/<year>/`)

- `documents.csv`: pages, words and warnings per report.
- `keyword_matches.csv`: every hit with page, snippet and AI verdict.
- `keyword_counts.csv`, `category_counts.csv`: validated counts and mentions per 10,000 words.
- `statements_ai.csv`: AI-coded statements (topic, level, direction, impact, key figure, response, page).
- `peer_topic_matrix.csv`, `dashboard_kpis.csv`: heatmap cells and KPI values.
- `keywords/keywords_final.csv`: the final keyword list with source and approval.

## Limitations

- The AI can still misjudge context, which is why there's a human review sample and an agreement KPI.
- Tagging uses the best 12 passages per company and topic, so it shows how strongly a company talks about a topic, not every single sentence.
- Only English reports are covered, and report length and structure differ between companies. Counts are therefore shown per 10,000 words.
- FY2024 has 10 companies, because Helvetia Baloise is excluded.

## Team

- **Data & parsing:** collected the reports and built the first parser and validation agent.
- **Review:** human check of the AI tags (the agreement KPI).
- **AI pipeline & dashboard:** Azure setup, the v2 pipeline, tagging and Power BI.
