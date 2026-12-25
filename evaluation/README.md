# Reading accuracy

Scores the fixed-rule reader (`backend/Agent/app/parsing.py`) on two public datasets. Results are in the [main README](../README.md#reading-accuracy-on-public-invoices).

1. Put the data in one folder outside this repository: `fatura/FATURA2.zip` from [Zenodo 10371464](https://zenodo.org/records/10371464) and a clone of the [ZUGFeRD corpus](https://github.com/ZUGFeRD/corpus) (commit `031269e9`) as `zugferd/corpus`. Also create an empty `cache` folder there.
2. Build the agent image, then run from the repository root:

```bash
DATA=/path/to/that/folder
python evaluation/fatura_sample.py "$DATA/fatura/FATURA2.zip" "$DATA/fatura"

run() {
  docker run --rm --network none -e PYTHONPATH=/app -e OMP_THREAD_LIMIT=1 \
    -v "$DATA/fatura:/fatura:ro" -v "$DATA/zugferd/corpus:/corpus:ro" -v "$DATA/cache:/cache" \
    -v "$PWD/evaluation:/evaluation:ro" -v "$PWD/backend/configs:/app/configs:ro" \
    aiinvoiceauditor/agent:1.0 python "/evaluation/$@"
}
run fatura_cache.py /cache/fatura.json      # text and answers, once
run zugferd_cache.py /cache/zugferd.json
run score.py /cache/fatura.json dev -v      # the part used for tuning, with every miss
run score.py /cache/fatura.json holdout     # the unseen part, totals only
```

Don't tune on the holdout, or it stops being unseen.

# Decision accuracy

Makes 360 synthetic invoices with known answers, runs each through the whole workflow and scores the decision: were invoices with a real error approved, and how many correct ones needed a person? Results are in the [main README](../README.md#decision-accuracy-on-synthetic-invoices).

`decision_cases.py` needs Python with Playwright and Chromium, to print the PDFs and scans. No network, database or Gemini key is used. From the repository root, with the agent image built:

```bash
CASES=/path/to/an/empty/folder/outside/the/repository
python evaluation/decision_cases.py "$CASES"

decide() {
  docker run --rm --network none -e PYTHONPATH=/app:/evaluation -e OMP_THREAD_LIMIT=1 -v "$CASES:/decisions" \
    -v "$PWD/evaluation:/evaluation:ro" -v "$PWD/backend/Agent/tests:/app/tests:ro" \
    -v "$PWD/backend/configs:/app/configs:ro" -v "$PWD/data/incoming:/data/incoming:ro" \
    aiinvoiceauditor/agent:1.0 python /evaluation/decision_score.py "$@"
}
decide run /decisions holdout && decide report /decisions holdout   # 240 invoices, 12 unseen layouts
decide run /decisions dev && decide report /decisions dev -v        # 120 invoices used for tuning, with every miss
```

To go faster, run parts at the same time: `decide run /decisions holdout 0/3`, then `1/3` and `2/3`, then the report.

# Question answering

48 questions about the ten sample invoices, with answers written from the documents before the system was asked. Results are in the [main README](../README.md#question-answering-on-48-questions).

```bash
docker build -t aiinvoiceauditor/agent:1.0 ./backend/Agent
bash evaluation/ask.sh score -v                         # replays Gemini's saved replies: no key, no network. CI runs this
GEMINI_API_KEY=your-key bash evaluation/ask.sh record   # asks Gemini for the replies that are missing
```

`ask_replies.json` holds Gemini's replies and embeddings. The replay shows whether the code still turns the same replies into the right answers. It can't show that Gemini itself changed: for that, empty the file to `{}` and record again. A changed prompt, model, question or ranking needs new replies, and the score says so.

When tuning a prompt, use `record tune` and `score tune -v`, and leave the 34 unseen questions for the final figure.
