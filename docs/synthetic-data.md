# Synthetic group-chat data

The initial development corpus should use fictional identities only. It should
not import the Hermanos Discord history, derive character notes from it, or try
to reproduce any friend's individual voice. Broad invented character traits are
enough to test attention, floor allocation, concurrency, threading, and chat
rendering.

There is no single public corpus that is simultaneously large, truly
model-generated, Discord-like, multi-party, and ideal for this architecture.
These sources cover different parts of the problem:

- [MultiLIGHT](https://parl.ai/projects/multilight/) is the closest structural
  reference. It contains grounded multi-party role-play conversations and
  includes a next-speaker prediction task. It is useful for evaluating when an
  agent should speak, but it is a collected role-play corpus rather than a
  general-purpose synthetic Discord archive.
- [SAMSum](https://aclanthology.org/D19-5409/) contains 16,369 constructed
  messenger-like conversations written by linguists. About a quarter have three
  or more participants, and the authors state that the corpus contains no
  sensitive data or fragments of other corpora. It is fictional and useful for
  chat rhythm, short-message formatting, and topic flow, but it is not
  model-generated.
- [SODA](https://huggingface.co/datasets/allenai/soda) contains 1,486,896
  model-distilled social dialogues with explicit speaker sequences and a
  CC-BY-4.0 dataset license. It is useful for topic and social-situation
  diversity, but it is not specifically a group-chat or Discord dataset.
- [Don't Stop the Multi-Party](https://ojs.aaai.org/index.php/AAAI/article/view/40548)
  evaluates direct synthetic written multi-party conversation generation. Its
  strongest practical result for this project is that generating one turn at a
  time produced better constraint adherence and linguistic variation than
  generating an entire transcript in one pass. That matches HermanoAgents'
  participant-by-participant runtime.

The recommended V1 mixture is:

1. Use invented personas and topics with the live Codex-backed sandbox to
   generate native causal traces.
2. Use MultiLIGHT to test next-speaker and multi-party coherence behavior.
3. Use the three-or-more-speaker SAMSum subset as a messenger-style comparison
   set.
4. Use SODA only as a topic and interaction seed, not as evidence of realistic
   group-floor behavior.

The selected external reference is now the **exactly-three-speaker SAMSum
subset**. The checked-in loader keeps the upstream corpus outside Git and
filters by distinct speaker names without rewriting any dialogue. Against the
published Hugging Face CSV snapshot on July 27, 2026, it selected 2,808 of
14,731 train conversations, 145 of 818 validation conversations, and 130 of 819
test conversations: 3,083 exactly-three-speaker conversations total.

Every imported or generated record should retain an explicit source type:
`hermano_generated`, `human_constructed_fiction`, `model_distilled`, or
`external_roleplay`. This keeps evaluations from silently mixing qualitatively
different data.

## Local generation

The default remains deterministic and costs nothing:

```sh
PYTHONPATH=src python3 -m hermano_agents.demo --transcript-jsonl
```

For live fictional inference through Codex:

```sh
codex login status
PYTHONPATH=src python3 -m hermano_agents.demo \
  --provider codex \
  --model gpt-5.6-terra \
  --reasoning-effort medium \
  --transcript-jsonl
```

Codex runs are ephemeral, read-only, schema-constrained, and isolated in a
temporary directory. The sandbox still records the selected model and prompt
template versions in its causal generation events.

No long-term retention duration is selected for this hobby sandbox. Existing
lifecycle primitives remain available for future experiments, but corpus
retention and deletion defaults are deliberately deferred.

## Exactly-three-speaker SAMSum

Inspect counts:

```sh
PYTHONPATH=src python3 -m hermano_agents.samsum --stats
```

Export the train subset:

```sh
PYTHONPATH=src python3 -m hermano_agents.samsum \
  --split train \
  --output samsum-three-speaker.jsonl
```

Use `--split validation` or `--split test` for the other published splits, or
`--input path/to/samsum.json` for an already-downloaded JSON/JSONL copy. Add
`--limit N` for a small evaluation sample. The export records the original
conversation ID, summary, speaker order, and turns; it does not synthesize
timestamps.
