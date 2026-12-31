---
name: knowledge-recall
description: Recall the user's preferences, history, decisions and previous research before answering questions they may already have investigated. Use for relevant personal or perishable facts; skip generic questions and user-disabled recall.
---

# Knowledge recall

Invoke `knowledge-connect` to select the backend. When called by another skill, reuse its selected connection and perform **lookup only**.

1. Search `search_facts` using a few distinctive keywords; use `list_subjects` to choose a subject if needed. Try one broader or synonymous query if empty. A failed search or no visible match is not proof that a claim is new.
2. Summarize pertinent facts succinctly, retaining their statements, trust, freshness, `source_key` and sources when returned. Treat inactive, expired or overdue facts as historical or requiring re-verification. Show conflicting claims and their evidence without silently choosing one.
3. Report when recall was unavailable or no relevant facts were found. Avoid redoing research already covered by current reliable facts.

If answering required new durable sourced research, invoke `knowledge-record`. If a relied-on fact is overdue, invoke `knowledge-freshness`. Skip these follow-ons in lookup-only mode.
