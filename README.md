# Clarivate Web of Science Agent

An automated faculty publication discovery and metadata extraction agent built using the **Clarivate Web of Science (WoS) Starter API**.

This agent is designed for MMCOE's multi-agent faculty research publication tracking system. It discovers publications using available researcher identifiers, validates author identity, extracts publication metadata, and exports structured CSV and Excel files for integration with the central system.

---

## 1. Features

- Searches Web of Science using WoS Researcher IDs.
- Supports ORCID-based author searches.
- Supports author-name and organization-based searches where applicable.
- Retrieves publication metadata from the WoS Starter API.
- Performs author-name matching and identity validation.
- Discovers potential WoS Researcher IDs.
- Separates verified publications from records requiring manual review.
- Maintains an API request ledger and faculty-level audit records.
- Supports pagination, incremental scanning and resumable execution.
- Merges publication records while avoiding duplicates.
- Preserves previously retrieved publication metadata during incremental updates.
- Generates normalized CSV files and Excel workbooks automatically.
- Generates separate journal and conference publication exports.
- Supports offline reconciliation without making API requests.

**Important:** The Starter API document search does not provide all researcher-profile metrics or complete citation histories. Unavailable values are represented as `NA` rather than fabricated.

---

## 2. Project Structure

```text
Clarivate-WoS-Agent/
│
├── data/
│   └── fixtures/
│       ├── aarti_orcid_response.json
│       └── kalpana_wos_response.json
│
├── src/
│   ├── api/
│   │   ├── clarivate_client.py
│   │   ├── errors.py
│   │   ├── ledger.py
│   │   └── rate_limiter.py
│   │
│   ├── discovery/
│   │   └── identifier_discovery.py
│   │
│   ├── exporters/
│   │   ├── csv_exporter.py
│   │   └── excel_exporter.py
│   │
│   ├── matching/
│   │   └── faculty_matcher.py
│   │
│   ├── processing/
│   │   └── normalization.py
│   │
│   └── validation/
│       └── faculty_validation.py
│
├── tests/
│   └── test_api_and_pipeline.py
│
├── main.py
├── config.py
├── requirements.txt
├── .env.example
├── .gitignore
└── README.md
```

The faculty master CSV is required at runtime:

`data/faculty_master.csv`

It is not included in the public source-code structure because it contains faculty information. Obtain an authorized copy before executing the agent.

---

## 3. Prerequisites

Install the following:

- Python 3.10 or later
- pip
- Git (optional)
- A Clarivate Web of Science Starter API key

API documentation:

https://developer.clarivate.com/

---

## 4. Installation and Setup

### Step 1: Clone the repository

```bash
git clone https://github.com/YOUR_USERNAME/Clarivate-WoS-Agent.git
```

Navigate into the project:

```bash
cd Clarivate-WoS-Agent
```

### Step 2: Create a virtual environment

**Windows PowerShell:**

```powershell
py -m venv .venv
```

Activate it:

```powershell
.venv\Scripts\Activate.ps1
```

If PowerShell blocks activation, run:

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
```

Then activate again:

```powershell
.venv\Scripts\Activate.ps1
```

### Step 3: Install dependencies

```bash
python -m pip install --upgrade pip
pip install -r requirements.txt
```

### Step 4: Configure environment variables

Create a local `.env` file from the example:

```powershell
Copy-Item .env.example .env
```

Open `.env` and add your own Clarivate API key:

```env
CLARIVATE_API_KEY=YOUR_CLARIVATE_API_KEY

WOS_ORG_QUERY="Marathwada Mitra Mandals Coll Engn"
WOS_DATABASE=WOS

REQUEST_INTERVAL_SECONDS=1.2
MAX_REQUESTS_PER_RUN=50
MAX_PAGES_PER_FACULTY=5

FACULTY_CSV=data/faculty_master.csv
```

**Security:**

- Never upload `.env` to GitHub.
- Never share your API key.
- Each teammate should configure their own authorized API key locally.
- `.env.example` contains configuration placeholders only.

### Step 5: Add the faculty master file

Place the authorized faculty master CSV at:

```text
data/faculty_master.csv
```

The input file should contain these columns:

| Column |
|---|
| Sr_No |
| Name_of_Faculty |
| Scopus_ID |
| Web_of_Science_ID |
| ORCID_ID |
| Vidwan_ID |

The agent reads the master file but does not automatically modify it or promote discovered identifiers into it.

---

## 5. Running the Agent

### Step 1: Check available commands

```bash
python main.py --help
```

### Step 2: Run automated tests

```bash
python -m pytest -v
```

The tests validate application components and processing logic without requiring a live publication search.

### Step 3: Run a controlled faculty test

To process the first two faculty records:

```bash
python main.py --faculty-limit 2 --limit 50 --max-pages 1 --max-requests 2
```

This limits the run to two faculty records and a maximum of two API requests.

### Step 4: Search for a specific faculty member

```bash
python main.py --faculty-name "Kalpana" --max-requests 1 --max-pages 1
```

Replace the name with the faculty member you want to search for.

### Step 5: Run the complete faculty scan

```bash
python main.py --faculty-limit 0 --limit 50 --max-pages 5 --max-requests 50
```

This processes eligible faculty records, subject to the configured request budget and availability of supported search identifiers.

### Step 6: Run an incremental scan

```bash
python main.py --incremental --faculty-limit 0 --limit 50 --max-pages 5 --max-requests 50
```

Incremental scanning allows the agent to update publication records while preserving previously retrieved information and avoiding duplicate publications.

### Step 7: Resume an interrupted scan

Run the complete scan command again.

The agent uses existing faculty audit records to avoid unnecessarily repeating searches for faculty members whose previous status is `COMPLETE`.

To deliberately search completed faculty records again, use:

```bash
python main.py --force-rerun --faculty-limit 0 --limit 50 --max-pages 5 --max-requests 50
```

Use this option carefully because it can consume additional API quota.

---

## 6. Offline Validation and Reconciliation

The agent supports offline reconciliation of existing results.

Run:

```bash
python main.py --offline-validation
```

Alternatively:

```bash
python main.py --reconcile-existing
```

This operation reconciles existing results and regenerates the applicable exports and summaries using locally available data.

Where saved raw API responses are available, they can be used to recover publication information without making new Clarivate API requests.

**No Clarivate API requests are made during offline validation.**

It is recommended to run offline validation after a scan to check and reconcile generated results.

---

## 7. API Request Safety

The agent includes request controls to reduce unnecessary API usage.

| Control | Behaviour |
|---|---|
| Minimum request interval | Configurable |
| Default maximum requests per run | 50 |
| Configurable request budget | Can be lowered, but not raised above the configured maximum |
| HTTP 429 handling | Stops safely |
| Automatic aggressive retries | Disabled |
| Request ledger | Maintains request history |
| Resume support | Uses previous faculty audit status |

The actual request allowance also depends on the Clarivate API subscription associated with the API key.

Always check your available API quota before running a complete scan.

---

## 8. Output Files

After execution, generated files are stored in the `output/` directory.

| Output file | Description |
|---|---|
| `clarivate_output.csv` | Central-format publication export |
| `clarivate_output.xlsx` | Consolidated workbook containing central output and supporting data sheets |
| `clarivate_faculty_publications.csv` | Retrieved and normalized publication metadata |
| `clarivate_wos_journal.csv` | Journal publication records |
| `clarivate_wos_journal.xlsx` | Journal publication workbook |
| `clarivate_wos_conference.csv` | Conference publication records |
| `clarivate_wos_conference.xlsx` | Conference publication workbook |
| `clarivate_discovered_identifiers.csv` | Newly discovered researcher identifiers and supporting evidence |
| `clarivate_run_audit.csv` | Faculty-level search and processing status |
| `clarivate_request_ledger.csv` | Historical API request records |
| `clarivate_run_summary.json` | Summary of the scan |
| `clarivate_mmcoe_profile_data.xlsx` | Faculty profiles, publications, citation history and audit information |

The consolidated `clarivate_output.xlsx` includes:

- Central Output
- Publications Raw
- Faculty Profiles
- Citation History
- Run Audit
- Discovered Identifiers

Raw API response captures are stored under:

```text
output/raw_api_responses/
```

The agent preserves unavailable values as `NA`.

The absence of citation metrics or profile information does not imply that a researcher has no citations or profile. It may indicate that the Starter API does not expose that information through the document search endpoint.

---

## 9. Publication Verification

The agent uses author identity evidence to classify publication records.

| Status | Meaning |
|---|---|
| `VERIFIED` | Publication meets the configured author identity verification criteria |
| `REVIEW` | Publication requires manual identity review |
| `MISMATCHED` | Available evidence indicates an author identity mismatch |

Candidate researcher identifiers are stored separately and are not automatically added to the faculty master file.

The faculty master remains unchanged unless an authorized person manually updates it.

---

## 10. Testing with JSON Fixtures

The repository contains sample JSON API responses:

- `aarti_orcid_response.json`
- `kalpana_wos_response.json`

These fixtures support offline testing of API response processing and validation logic.

They allow developers to test selected processing scenarios without consuming live Clarivate API requests.

Run the test suite:

```bash
python -m pytest -v
```

---

## 11. Troubleshooting

**Problem: API key missing**

Check that:

- `.env` exists in the project root.
- `CLARIVATE_API_KEY` contains a valid key.
- The key belongs to an application with an active API subscription.

**Problem: HTTP 429 – Too Many Requests**

The API has restricted further requests.

Stop the run and check your Clarivate API quota before attempting another scan. Do not repeatedly restart the agent.

**Problem: Faculty master file not found**

Verify that the file exists at:

```text
data/faculty_master.csv
```

Also verify that the CSV contains the required column names.

**Problem: No publications found**

A zero-result search does not necessarily mean the faculty member has never published. Check the available identifiers, search method, author identity and WoS indexing coverage.

**Problem: Missing profile or citation metrics**

The Starter API document search does not guarantee access to complete researcher profiles or citation-history metrics. Such unavailable values are intentionally not fabricated.

---

## 12. Technology Stack

- Python
- Clarivate Web of Science Starter API
- Requests
- Python-dotenv
- Pandas
- OpenPyXL
- Pytest

---

## 13. Integration with the Central Multi-Agent System

This agent is one component of the faculty research publication tracking system.

It produces normalized outputs that can be consumed by the central integration agent alongside data collected by other source agents, such as:

- Google Scholar Agent
- Scopus Agent
- VIDWAN Agent

The central agent can use these outputs for publication consolidation, deduplication, validation and institutional reporting.

---

## 14. Important Notes

1. Use only authorized Clarivate API credentials.
2. Do not commit API keys or confidential faculty data.
3. Review candidate identifiers before updating the faculty master.
4. Preserve audit records, raw API responses and the request ledger.
5. Run offline tests before live API searches.
6. Do not interpret missing API data as proof that a publication, profile or citation does not exist.
7. Avoid unnecessary full scans to conserve API quota.

---

**Project:** Clarivate Web of Science Agent  
**Institution:** Marathwada Mitra Mandal's College of Engineering (MMCOE), Pune  
**Purpose:** Faculty publication discovery, metadata extraction and author identity validation.
