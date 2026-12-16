# MMCOE Google Scholar Agent

## Overview

The **MMCOE Google Scholar Agent** is an automated Python-based Google Scholar publication tracking system designed for MMCOE faculty.

The agent uses **SerpAPI Google Scholar** to:

- Fetch faculty Google Scholar profiles.
- Use manually verified Scholar profile URLs whenever available.
- Discover profiles by name combinations only when a saved URL is unavailable.
- Fetch **all available publications** from each faculty member's Scholar profile.
- Maintain publication history across weekly runs.
- Add only genuinely new publications.
- Update citation counts and other refreshable publication information.
- Prevent duplicate publication records.
- Maintain exactly two primary CSV files.

---

# Key Features

### 1. Saved URL First

The most important rule of the agent is:

> **If a faculty member has a `profile_url` saved in `faculty_profiles.csv`, the agent directly uses that URL.**

It does **not**:

- Search Google Scholar by name.
- Try different name combinations.
- Verify the email again.

This is especially useful for faculty whose Scholar profile is associated with an email domain other than `@mmcoe.edu.in`.

Example:

```text
Dr. Ms. Girija Girish Chiddarwar
    ↓
Saved Scholar URL
    ↓
Directly access Scholar profile
    ↓
Fetch publications
```

---

### 2. Name Discovery for Empty URLs

If `profile_url` is empty, the agent performs profile discovery.

The workflow is:

```text
Faculty Name
    ↓
Name combinations
    ↓
Google Scholar search through SerpAPI
    ↓
Find possible Scholar profiles
    ↓
Verify institutional email
    ↓
Select matching profile
    ↓
Save profile URL
```

Once the URL has been saved, future weekly runs use the URL directly.

---

# Project Structure

```text
mmcoe_scholar_agent_serpapi/
│
├── app.py
├── scholar_agent.py
│
├── data/
│   └── faculty_master.csv
│
└── outputs/
    ├── faculty_profiles.csv
    ├── faculty_publications.csv
    │
    └── backup/
        ├── faculty_profiles.csv
        └── faculty_publications.csv
```

---

# Main Files

## `app.py`

This is the main application entry point.

Run the complete agent using:

```bash
python app.py
```

It is responsible for:

- Reading faculty profiles.
- Selecting saved-URL or discovery mode.
- Calling `scholar_agent.py`.
- Maintaining the publication database.
- Preventing duplicate publications.
- Updating existing publications.
- Saving progress after each faculty.

---

## `scholar_agent.py`

This contains the Google Scholar and SerpAPI logic.

It handles:

- Scholar profile discovery.
- Saved profile URL processing.
- Author ID extraction.
- Publication retrieval.
- Pagination.
- Profile information.
- Citation information.
- Publication parsing.

---

# CSV Files

The agent maintains exactly two primary CSV files.

## 1. `faculty_profiles.csv`

This is the **faculty profile master file**.

Important fields include:

```text
faculty_name
profile_name
profile_url
verified_email
affiliation
research_interests
citations
citations_all
citations_since_year
h_index_all
h_index_since_year
i10_index_all
i10_index_since_year
profile_status
search_query_used
error
```

### `profile_url`

This is the most important field for weekly polling.

Example:

```text
https://scholar.google.com/citations?user=XXXXXXXX
```

If this field contains a URL:

```text
→ Direct Scholar profile access
→ No name search
→ No email verification
```

If this field is empty:

```text
→ Name discovery
→ Candidate search
→ Email verification
→ Profile URL discovery
```

---

# 2. `faculty_publications.csv`

This is the **publication master database**.

It contains all publications collected from all faculty members.

The 18-column format is:

```text
1.  Sr. No.
2.  Name of Department
3.  Name of Faculty
4.  Author(s)
5.  Journal/ conference
6.  National/ International
7.  Name of Journal/ Conference
8.  Title of paper
9.  Volume & Issue number, Page number
10. Month and Year of Paper Publication
11. URL of Journal/Conference
12. URL of the research paper
13. ISSN/ISBN Number
14. Q1/Q2/Q3/Q4
15. Impact Factor
16. Is Journal/conference Indexed
17. Cite this ( plain Text)
18. Number of Citations received till date
```

---

# Weekly Polling Workflow

The agent is designed to run once every week.

For every faculty:

```text
Read faculty_profiles.csv
        ↓
Is profile_url available?
       / \
     YES  NO
      ↓    ↓
Direct    Search by
URL       name
      ↓    ↓
      Scholar profile
           ↓
    Fetch all publications
           ↓
Compare with existing publications
           ↓
      New paper?
       /      \
     YES      NO
      ↓        ↓
   Append    Ignore
      ↓
Update citations where necessary
      ↓
Save CSV
```

---

# Publication Persistence

The agent does **not** recreate the publication database every week.

Existing publications are preserved.

For example, suppose Kalpana Thakre currently has:

```text
Sr. No. 1 → Paper A
Sr. No. 2 → Paper B
...
Sr. No. 69 → Paper 69
```

During the next weekly run:

### No new paper

The database remains:

```text
1 → 69
```

### One new paper

The new paper becomes:

```text
Sr. No. 70
```

### Three new papers

They become:

```text
Sr. No. 70
Sr. No. 71
Sr. No. 72
```

The existing papers are never duplicated.

---

# Duplicate Prevention

The agent identifies publications using the faculty and publication URL.

Google Scholar publication URLs can contain important query parameters such as:

```text
citation_for_view=...
```

These parameters are preserved when generating the publication key.

This prevents different Google Scholar publications from incorrectly being treated as the same paper.

If a publication URL is unavailable, the agent falls back to:

```text
Faculty + Publication Title + Publication Year
```

---

# Citation Updates

When an existing publication is found again during a weekly run, the agent does not create another row.

Instead, refreshable fields can be updated, especially:

```text
Number of Citations received till date
```

Therefore, the publication database remains historical while citation information can stay current.

---

# All Publications

The agent fetches publications using pagination.

For example:

```text
Page 1 → publications 1–20
Page 2 → publications 21–40
Page 3 → publications 41–60
Page 4 → publications 61–80
...
```

The process continues until the Scholar profile has no more publications available.

Therefore, the agent is designed to store the **complete publication history available from the faculty's Scholar profile**, not just the latest 20 papers.

---

# Running the Agent

## Run all faculty

```bash
python app.py
```

This is the normal weekly command.

---

## Test only one faculty

```bash
python app.py --limit 1
```

Useful for testing changes before running the complete faculty list.

---

## Control request delay

```bash
python app.py --delay 2
```

This adds a delay between SerpAPI requests.

---

## Control maximum publication pages

```bash
python app.py --max-pages 100
```

The default maximum is 100 pages per faculty.

---

# SerpAPI Configuration

The agent requires a SerpAPI API key.

### Windows CMD

```cmd
set SERPAPI_API_KEY=YOUR_API_KEY
```

### Windows PowerShell

```powershell
$env:SERPAPI_API_KEY="YOUR_API_KEY"
```

For a permanent Windows environment variable:

```cmd
setx SERPAPI_API_KEY "YOUR_API_KEY"
```

After using `setx`, open a new terminal.

**Never commit the API key to GitHub or place it directly inside Python source code.**

---

# Recommended Weekly Procedure

Before the weekly run:

1. Make sure the SerpAPI quota is available.
2. Do not delete `faculty_profiles.csv`.
3. Do not delete `faculty_publications.csv`.
4. Check that saved Scholar URLs remain present.
5. Run:

```bash
python app.py
```

The agent will then:

```text
Read existing profiles
        ↓
Use saved URLs wherever available
        ↓
Discover only empty URLs
        ↓
Fetch all publications
        ↓
Compare with existing database
        ↓
Add only new papers
        ↓
Update citation information
        ↓
Save progress
```

---

# Important Data Rule

### Do not delete existing publication records.

`faculty_publications.csv` is the historical publication database.

The agent depends on the existing records to determine whether a paper is new or already stored.

If the CSV is deleted, the agent will treat previously collected papers as new again.

---

# Backup

Before processing, the agent creates a backup of the maintained CSV files in:

```text
outputs/backup/
```

The two maintained files are:

```text
faculty_profiles.csv
faculty_publications.csv
```

---

# Console Output

A saved-URL faculty should appear similar to:

```text
[1/36] SAVED URL: Dr. Ms. Kalpana Sunil Thakre
  Saved profile URL found -> using URL directly.
  Fetching publications page 1...
```

A faculty without a saved URL should appear similar to:

```text
[2/36] NAME DISCOVERY: Faculty Name
  Search: ...
  Author candidates found: ...
```

The final summary reports:

```text
RUN FINISHED
Faculty processed: ...
Direct saved-URL faculty: ...
Empty-URL discovery faculty: ...
Matched profiles this run: ...
New publications added: ...
Existing publications updated: ...
Total publications stored: ...
```

---

# Important Design Principles

The agent follows these principles:

### Saved URL has priority

```text
Saved URL > Name Search
```

### Existing data is preserved

```text
Existing publication + New weekly data
                    ↓
             Merge, don't replace
```

### New papers are appended

```text
Existing papers → remain
New papers → added after existing records
```

### Duplicate papers are ignored

```text
Already exists → do not add again
```

### Citation information is refreshed

```text
Existing paper → update citation count
```

### Only two maintained CSVs

```text
faculty_profiles.csv
faculty_publications.csv
```

---

# Example Weekly Scenario

Suppose the database contains:

```text
Kalpana Thakre → 69 publications
Girija Chiddarwar → 25 publications
Faculty C → 42 publications
```

One week later:

```text
Kalpana Thakre → 1 new paper
Girija Chiddarwar → 2 new papers
Faculty C → no new papers
```

After the run:

```text
Kalpana Thakre → 70 publications
Girija Chiddarwar → 27 publications
Faculty C → 42 publications
```

No old publication is duplicated.

---

# Troubleshooting

## Agent searches for a faculty who already has a URL

Check `faculty_profiles.csv` and make sure:

```text
profile_url
```

contains the complete Scholar profile URL.

A saved URL should cause:

```text
SAVED URL
```

mode instead of:

```text
NAME DISCOVERY
```

---

## Publication count is lower than expected

Check:

- Scholar profile URL.
- SerpAPI response.
- Pagination output.
- API quota.
- Publication pages returned by Scholar.

---

## Duplicate publications appear

Do not manually delete the entire database.

First check:

- `URL of the research paper`
- Google Scholar citation URL
- Whether the publication has a unique Scholar citation identifier.

---

## SerpAPI returns HTTP 429

HTTP 429 means the API request limit/quota has been exceeded.

Stop repeated runs until the quota becomes available.

---

# Final Architecture

```text
                    MMCOE FACULTY
                          │
                          ▼
                faculty_profiles.csv
                          │
                ┌─────────┴─────────┐
                │                   │
          URL available        URL empty
                │                   │
                ▼                   ▼
        Direct Scholar URL     Name Discovery
                │                   │
                │             Email Verification
                │                   │
                └─────────┬─────────┘
                          ▼
                  Scholar Profile
                          │
                          ▼
                Fetch ALL Publications
                          │
                          ▼
             faculty_publications.csv
                          │
                ┌─────────┴─────────┐
                │                   │
          Existing Paper       New Paper
                │                   │
                ▼                   ▼
        Update citations       Append row
                │                   │
                └─────────┬─────────┘
                          ▼
                  Weekly Database
```

---

# Summary

The MMCOE Google Scholar Agent is designed as a **persistent weekly publication monitoring system**.

Its core behavior is:

```text
Saved Scholar URL
       ↓
Direct profile access
       ↓
Fetch all publications
       ↓
Compare with historical CSV
       ↓
Existing → preserve/update
New → append
       ↓
Save
```

This allows the agent to continuously maintain the MMCOE faculty publication database without repeatedly performing unnecessary Scholar name searches or creating duplicate publication records.