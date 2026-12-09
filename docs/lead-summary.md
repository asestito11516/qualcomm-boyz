# Lead summary across runs

For an engineering lead who has to tell non-technical people where testing
stands, without reading run files or failure reports.

```bash
teststation summary                    # Markdown on screen
teststation summary -o summary.md --link-base http://lab-pc:8000
teststation summary --json             # everything, for scripts
teststation evaluate runs --summary summary.md   # right after a batch
```

In the web app it is the **Lead summary** page (`/summary`); "Download for
email" saves the same Markdown, with links back to the server.
Data: `GET /api/summary` (`?ai=0` to skip the AI), `GET /api/summary/markdown`.

## Each run

Every run also gets its own short summary in plain words: what was tested
and where, what went wrong (e.g. "the “read id” check gave 60 when 165 was
expected"), the likely cause, and what should happen next. It shows under
**In short** on each run's page, and under **Each run** on the Lead summary
page.

```bash
teststation summary runs/i2c_sensor_read_003.yaml   # one or more run files
```

Data: `GET /api/runs/<file>/summary` (`?ai=0` skips the AI). The server
keeps each run's summary until its run file or preset changes, so opening a
run again does not call the AI again; a failed AI call is not kept.

## What it says

| Part | How it is worked out |
| --- | --- |
| Readiness | By fixed rules (below), with each reason in words. |
| Pass rate | Passed runs out of the runs that could be read. |
| Top problems | Up to 5 checks that failed most, grouped by test, step and how they failed ("gave the wrong value", "never recorded a result"), with the likely cause (device or test station, from the pre-run health check) and links to each run and its failure report. |
| Open issues | Unreadable run files, failures not yet reviewed (`teststation review`), test station faults, results not saved or out of date. Each links to its run. |
| By test | Runs, passes and pass rate per preset. |
| In short | A paragraph saying all of the above in plain words. |

Readiness rules (`summary.py`):

| Signal | When |
| --- | --- |
| Not ready | No readable runs, or pass rate below 80%. |
| Ready with caution | Pass rate 80–94%, or any open issue. |
| Ready | Pass rate 95% or more and no open issues. |

`teststation summary` exits 0 only when ready, so a script can gate on it.

## AI-written paragraph (optional)

Every number, the readiness and the lists are worked out by rule. Only the
"In short" paragraph may be written by Gemini through GCP Vertex AI, the
same provider and variables the SCRUM-51 reporter uses (`GCP_API_KEY`,
`GCP_MODEL`; see `.env.gcp.example`). The model only gets the worked-out
facts (no file names, readings or links), is told not to change any number,
and the page labels its text as AI-written. Without a key, or if the call
fails or takes too long, a template writes the paragraph and the summary
records why (`llm.llm_status`).

## Timing

The summary is built from the run files on request, so it is ready as soon
as a batch ends. Without AI it takes well under a second; the AI call has a
40-second deadline (one retry only if time allows), so the whole summary is
always ready in under a minute. Each summary records `generation_seconds`.

## Clarity review

The acceptance criteria ask for one real lead to review the wording. To do
that, generate the summary for a real batch, send the Markdown to the lead,
and ask: could you pass this on as-is? Which words would you change? Record
the answer on the ticket.
