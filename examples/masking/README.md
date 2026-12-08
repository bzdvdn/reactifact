# Prompt masking

Send a directory of employees to a model that never learns who they are:
names, emails, phones and SSNs leave as typed placeholders
(`[[PERSON:EMP-010]]`, `[[EMAIL:…]]`), the model analyses the table anyway, and
the reply is restored before the artifact is committed.

The application prompt is a normal production prompt — role, data, questions —
and knows nothing about placeholders. The wrapper adds one short system hint
when a request actually contains them.

```text
[system]
You are a compensation analyst at Northwind. Answer strictly from the
directory you are given; do not invent rows. Amounts are whole USD.

[system]
Opaque identifiers of the form [[TYPE:label]] stand for redacted real values.
Copy them exactly as written; never translate, expand, guess or invent them.

[user]
ID,FullName,Email,Phone,SSN,Position,Department,Project,Salary
EMP-010,[[PERSON:EMP-010]],[[EMAIL:breg5b33]],[[PHONE:b53hvjgw]],[[US_SSN:ii7y3cos]],Backend Developer,Operations,Project-15,145000
…
```

The model answers with the same tokens, the wrapper restores them, and the
application gets a typed `Report` (or free text) with real values.

## Run

```bash
# Offline: a stand-in model answers from the masked table. No key, no network.
python -m examples.masking            # free text (chat-style)
python -m examples.masking --json     # typed Report through structured()

# Live: the same prompt to a real provider from .env
cp examples/masking/.env.example .env # OPENROUTER_API_KEY or OPENAI_BASE_URL
python -m examples.masking --live
python -m examples.masking --live --json
```

`--live` goes through `from_env()`: OpenRouter first, then any OpenAI-compatible
endpoint (Ollama, vLLM, LM Studio). The privacy invariant is always enforced;
correctness is checked against the reference in offline mode and *reported*
(`[check] …`) in live mode, because the answer is the model's.

## What your app actually writes

Masking does not need a custom provider. The whole integration is one wrapper
around whatever provider you already build:

```python
from reactifact import RuntimeResources
from reactifact.providers import from_env

from examples.masking.policy import build_llm

resources = RuntimeResources(llm=build_llm(from_env()))
```

`OfflineAnalyst` and `RecordingProvider` in `offline.py` are **demo
scaffolding**: one makes the example run without a key, the other lets the CLI
print the wire. Your application replaces both with a real provider and a
trace — it never subclasses `LLMProvider` for masking.

## Two output contracts, one prompt

- **Free text** (`Analysis`) — what a chat-style app does: `llm.chat([...])`.
- **Typed** (`Report`) — what an API does: `llm.structured(Report, ...)`, then a
  field-by-field `compare()` against the deterministic reference.

Both go through the same `MaskingLLM`; `structured()` is inherited from the
provider contract and calls `complete()`, so JSON values are restored too.

## What it demonstrates

- **Masking is invisible to the app.** No step, prompt template or RAG context
  knows about placeholders; the wrapper owns the wire format.
- **Selective by design.** People are a dictionary (the HR system knows its
  employees), emails and SSNs use the conservative regex defaults, phones need
  an explicit pattern. Role, department, project and salary stay readable —
  that is what makes the analysis possible.
- **Kinds are domain vocabulary.** `PERSON`, `EMAIL`, `PHONE`, `US_SSN` come
  from `kinds.py`; the person label is the business ID, so `[[PERSON:EMP-010]]`
  lines up with the readable `EMP-010` column.
- **Deterministic tokens, per-call vault.** The reverse map only holds values
  that matched in this request — memory grows with the prompt, not with the
  directory.
- **Fail closed.** `api_key`/`bearer` are `block`: a detected secret raises
  before the network call.
- **Checked, not assumed.** `main()` exits non-zero if any original appears in
  the wire or any placeholder survives into the artifact.

## Structure

```text
examples/masking/
  kinds.py       Kind(StrEnum): PERSON, EMAIL, PHONE, US_SSN, DEPARTMENT, PROJECT
  directory.py   Employee + ten rows + the CSV block
  prompts.py     production SYSTEM + QUESTIONS (no placeholder talk)
  models.py      DirectoryRequest · Analysis (text) · Report/TopEmployee (typed)
  policy.py      what is masked and what stays: build_llm, PHONE, aliases
  offline.py     demo scaffolding: OfflineAnalyst + RecordingProvider (not a pattern)
  pipeline.py    TEXT_PIPELINE and JSON_PIPELINE
  runner.py      RecordingProvider, run_demo, expected_report, check/compare
  main.py        CLI: --live, --json, printing only
  .env.example   optional live mode
```

The masking stack itself is `reactifact.masking`; the narrative guide is
[Trust & safety](../../docs/en/safety.md).
