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
