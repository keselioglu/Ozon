"""One offer through the pipeline: facts -> holds -> retrieval -> shade -> fields -> copy (Haiku or fake) -> status.

Deterministic code does everything except the wording of 4180 / 4191. A held offer gets no model call. A result
follows the rulebook's output_contract, plus the evidence behind it. Nothing here writes to Ozon.
"""
import hashlib
import json
from datetime import datetime

from . import (PIPELINE_VERSION, PROMPT_VERSION, copygen, costs, decide, facts as F, fields as FL, retrieval,
               shade, state as S, validate)


class Context:
    def __init__(self, rules, index, schema, state, client, usage=None, escalator=None, now=None):
        self.rules = rules
        self.index = index
        self.schema = schema
        self.state = state
        self.client = client
        self.usage = usage or costs.UsageLog()
        self.escalator = escalator
        self.now = now or datetime.now().isoformat(timespec="seconds")

    @property
    def fingerprints(self):
        return {"rules": self.rules.fingerprint, "query": self.index.catalog.fingerprint if self.index else None,
                "schema": hashlib.sha256(json.dumps(self.schema.doc, sort_keys=True).encode()).hexdigest()[:16],
                "pipeline": PIPELINE_VERSION}


def _metrics(ev):
    if ev is None:
        return {"csv_row": None, "popularity": None, "order_conversion_pct": None}
    return {"csv_row": ev.csv_row, "popularity": ev.popularity, "order_conversion_pct": ev.order_conversion_pct}


def _snapshot_id(offer):
    snap = json.dumps(offer.get("supplier_snapshot") or {}, sort_keys=True, ensure_ascii=False)
    return "sha256:" + hashlib.sha256(snap.encode("utf-8")).hexdigest()[:16]


def generate_copy(offer, facts, type_key, search, ctx, approved_base):
    """-> dict(answer, checked, attempts, cached, simulated, problem)"""
    req = copygen.build_request(offer, facts, type_key, ctx.rules, search, approved_base)
    model = getattr(ctx.client, "model", "?")
    key = S.cache_key(req, getattr(ctx.client, "cache_tag", model), ctx.fingerprints)
    offered = {o["id"] for o in req["payload"]["options"]}
    fact_ids = {f["id"] for f in req["payload"]["facts"]}
    hit = ctx.state.cache_get(key) if ctx.state else None
    if hit:
        ctx.usage.add(offer["offer_id"], "copy", model, hit.get("usage"), 0.0, cached=True,
                      simulated=hit.get("simulated", False))
        d, prob = copygen.parse(hit["raw"])
        checked = copygen.check_output(d, req, facts, type_key, ctx.rules, offered, fact_ids) if d else None
        return {"answer": d, "checked": checked, "attempts": 0, "cached": True,
                "simulated": hit.get("simulated", False), "problem": prob, "request_chars": len(req["user"])}
    attempts, repair, d, checked, prob, raw = 0, None, None, None, None, ""
    while attempts < 2:
        try:
            with costs.Timer() as t:
                raw, usage, used_model = ctx.client.complete(req, offer["offer_id"], repair)
        except costs.BudgetExceeded as e:
            prob = f"spend cap reached, no call made: {e}"
            break
        except Exception as e:          # API / network error: review, never a crash or a guess
            prob = f"model call failed: {type(e).__name__}: {str(e)[:160]}"
            break
        ctx.usage.add(offer["offer_id"], "copy" if attempts == 0 else "repair", used_model, usage, t.seconds,
                      retry=attempts, simulated=getattr(ctx.client, "simulated", False))
        attempts += 1
        if getattr(ctx.client, "last_stop", None) == "max_tokens":
            d, prob = None, f"answer cut off at the {req['max_tokens']}-token limit (no retry: it would be cut off again)"
            break
        d, prob = copygen.parse(raw)
        if d is None:
            repair = (raw or "(empty)", f"Your answer was not valid ({prob}). Return only the JSON object.")
            continue
        checked = copygen.check_output(d, req, facts, type_key, ctx.rules, offered, fact_ids)
        if not (checked["title_problems"] or checked["desc_problems"] or checked["other"]):
            break
        repair = (raw, copygen.repair_message(checked))
    if d is not None and ctx.state:
        ctx.state.cache_put(key, {"raw": raw, "model": model, "usage": None,
                                  "simulated": getattr(ctx.client, "simulated", False),
                                  "offer_id": offer["offer_id"]})
    return {"answer": d, "checked": checked, "attempts": attempts, "cached": False,
            "simulated": getattr(ctx.client, "simulated", False), "problem": prob,
            "request_chars": len(req["user"])}


def run_offer(offer, ctx):
    rules = ctx.rules
    offer_id = offer["offer_id"]
    live = offer.get("live_fields") or {}
    facts = F.extract(offer, rules)
    tk_fact = facts.fact("type_key")
    type_key = tk_fact.value or facts.get("live_type")
    holds = [t for s, _, t in facts.issues if s == "hold"]
    reviews, notes, withheld = [], [], set()
    for sev, fid, text in facts.issues:
        if sev == "review":
            reviews.append(f"{fid}: {text}")
            if fid not in ("*", "variant"):
                withheld.add(fid)
        elif sev == "note":
            notes.append(f"{fid}: {text}")

    # human edits since the observed baseline lock their fields
    edits = ctx.state.manual_edits(offer_id, live) if ctx.state else {}
    for fid, e in edits.items():
        reviews.append(f"{fid}: changed on Ozon since {e['since']} (human edit, protected)")
        withheld.add(fid)

    # retrieval (deterministic; runs for held offers too, as a preview)
    search = retrieval.search(ctx.index, facts, type_key, rules)
    if search["search_status"] == "lookup_incomplete":
        reviews.append("4180: query lookup incomplete (" + search.get("note", "") + ")")
        withheld.add("4180")
    elif search["search_status"] == "suggested":
        search["suggestion"] = retrieval.suggestion(facts, type_key, rules)
    primary = search.get("primary")

    # shade preview (10097 is protected: review until group + approval)
    sh = shade.preview(facts, rules)
    group_state, group_note = shade.group_check([{
        "offer_id": offer_id, "size": offer_id.split("-")[-1], "live_10097": live.get("10097"),
        "colour_name": facts.get("colour_name"), "supplier_sizes": None}])
    active_10097 = "10097" in (ctx.schema.for_type(offer.get("ozon_type_id")) or {}).get("active_fields", {})
    if sh["preview"] and active_10097:
        reviews.append(f"10097: shade preview '{sh['preview']}' waits for a verified colour group and approval "
                       f"({group_note})")
    elif sh["preview"]:
        notes.append(f"10097: shade preview '{sh['preview']}' (field not active for this type)")
    elif active_10097:
        reviews.append("10097: no shade preview (" + "; ".join(sh["notes"]) + ")")
    withheld.add("10097")

    # dictionary fields
    schema_entry = ctx.schema.for_type(offer.get("ozon_type_id"))
    if schema_entry is None:
        reviews.append("*: no Ozon schema for this type: dictionary fields not checked")
    field_results = FL.propose(facts, rules, schema_entry, live, type_key, locked=set(edits)) if schema_entry else []
    changes = []
    for fr in field_results:
        if fr.review:
            reviews.append(f"{fr.field_id}: {fr.review}")
            withheld.add(fr.field_id)
        elif fr.change and fr.field_id not in withheld:
            changes.append(fr.change)
    for fid, text in FL.review_only(facts, live):
        reviews.append(f"{fid}: {text}")
    if live.get("23171") and validate.is_keyword_dump(live.get("23171"), type_key, rules):
        reviews.append("23171: existing hashtags are a keyword list; flagged, not deleted or reused; no new theme "
                       "tag is supported")

    # copy (one model call per eligible offer; none on hold)
    copy_info, description_state = None, None
    approved = ctx.state.approved_base(offer_id) if ctx.state else None
    if not holds and ctx.client is not None:
        cg = generate_copy(offer, facts, type_key, search, ctx, approved)
        d, ch = cg["answer"], cg["checked"]
        copy_info = {"attempts": cg["attempts"], "cached": cg["cached"], "simulated": cg["simulated"],
                     "parse_problem": cg["problem"], "answer": d,
                     "title_problems": ch["title_problems"] if ch else None,
                     "description_problems": ch["desc_problems"] if ch else None,
                     "other_problems": ch["other"] if ch else None,
                     "request_chars": cg["request_chars"]}
        if d is None:
            reviews.append(f"4180/4191: copy generation failed ({cg['problem']})")
            withheld |= {"4180", "4191"}
        else:
            # 4180
            if "4180" in withheld:
                pass
            elif ch["title_problems"] or ch["other"]:
                reviews.append("4180: generated title rejected: " + "; ".join((ch["title_problems"] +
                                                                                ch["other"])[:4]))
                withheld.add("4180")
            elif "4180" in edits:
                pass
            else:
                if (live.get("4180") or "").strip() != d["title"].strip():
                    changes.append({"field_id": "4180", "before": live.get("4180"), "value": d["title"].strip(),
                                    "evidence": [f"facts {', '.join(d['evidence'][:8])}",
                                                 f"primary query row {primary.csv_row}" if primary else
                                                 "no measured query"],
                                    "reason": "title from verified facts and the selected search terms"
                                              + (" (simulated copy)" if cg["simulated"] else "")})
            # 4191
            placement = None if d["placement"] == "none" else d["placement"]
            para = d["paragraph"] if placement else None
            description_state = {
                "source_ref": offer.get("supplier_url"), "supplier_revision": _snapshot_id(offer),
                "base_ru": approved, "base_preview_ru": None if approved else d["base_ru"],
                "option_id": d["option_id"] or None, "inserted_text": para, "placement": placement,
                "characters": len(ch["combined"]), "combined_preview": ch["combined"],
                "problems": ch["desc_problems"]}
            if ch["desc_problems"]:
                reviews.append("4191: description withheld: " + "; ".join(ch["desc_problems"][:4]))
                withheld.add("4191")
            elif not approved:
                reviews.append("4191: no approved Russian base: translation preview for review")
                withheld.add("4191")
            elif "4191" not in withheld:
                if validate.normalize_4191(live.get("4191") or "") != ch["combined"]:
                    changes.append({"field_id": "4191", "before": live.get("4191"), "value": ch["combined"],
                                    "evidence": [f"approved base ({ctx.state.approved[offer_id]['approved_at']})",
                                                 f"facts {', '.join(d['evidence'][:8])}"],
                                    "reason": "approved base plus verified paragraph"})
    elif holds:
        notes.append("no model call: the offer is on hold")

    # optional escalation: advice only, after the deterministic decision
    if ctx.escalator is not None and not holds and reviews:
        adv = ctx.escalator.advise(offer, facts, reviews)
        if adv:
            notes.append(f"advisory ({adv['model']}): {adv['text']}")

    status = decide.status_for(holds, reviews, changes)
    result = {
        "status": status,
        "offer_id": offer_id,
        "case_id": offer.get("case_id"),
        "type_key": type_key,
        "type_note": tk_fact.note or None,
        "search_status": search["search_status"],
        "primary_query": primary.query if primary else None,
        "primary_metrics": _metrics(primary),
        "secondary_concepts": [{"query": s.query, **_metrics(s), "concepts": s.concepts}
                               for s in search.get("supporting") or []],
        "suggestion": search.get("suggestion"),
        "preview": {"title": (copy_info or {}).get("answer", {}).get("title") if copy_info and copy_info["answer"]
                    else None,
                    "description": description_state["combined_preview"] if description_state else None,
                    "shade_10097": sh["preview"], "shade_notes": sh["notes"],
                    "simulated": bool(copy_info and copy_info["simulated"])},
        "changes": changes,
        "withheld_fields": sorted(withheld),
        "description_state": description_state,
        "history": {
            "source_snapshot": {"id": _snapshot_id(offer),
                                "read_at": (offer.get("supplier_snapshot") or {}).get("read_at")},
            "rules_version": rules.version, "query_version": ctx.index.catalog.fingerprint if ctx.index else None,
            "pipeline_version": PIPELINE_VERSION, "prompt_version": PROMPT_VERSION,
            "last_optimized_at": ctx.now, "published_before": live, "published_after": None,
            "manual_edits": edits,
            "primary_and_supporting_terms": [{"query": e.query, "csv_row": e.csv_row} for e in
                                             ([primary] if primary else []) + list(search.get("supporting") or [])]},
        "review": ([f"HOLD: {h}" for h in holds] + reviews),
        "notes": notes,
        "candidates": [e.as_dict() for e in search.get("candidates") or []],
        "rejected_sample": [e.as_dict() for e in (search.get("rejected") or [])[:15]],
        "rejected_count": search.get("rejected_count", 0),
        "fields": [fr.as_dict() for fr in field_results],
        "facts": facts.as_dict(),
        "copy": copy_info,
    }
    return decide.enforce(result) if status == "hold" else result


def run(offers, ctx):
    results = [run_offer(o, ctx) for o in offers]
    if ctx.state:
        ctx.state.save_cache()
    return results


class Escalator:
    """Stronger model for one named ambiguity, only when enabled and budgeted. Advice goes to the notes: it never
    changes a status, a change or a hold."""

    def __init__(self, client, model, budget, kinds=("brand", "composition", "type")):
        self.client, self.model, self.budget, self.kinds = client, model, budget, kinds

    def advise(self, offer, facts, reviews):
        topic = next((r for r in reviews if any(k in r.lower() for k in self.kinds)), None)
        if not topic:
            return None
        prompt = (f"Offer {offer['offer_id']}. Open question: {topic}\nSupplier facts: "
                  f"{json.dumps(facts.as_dict()['facts'], ensure_ascii=False)[:3000]}\n"
                  "Give a short recommendation for the human reviewer (2 sentences).")
        try:
            self.budget.check(self.model, prompt, 300)
            r = self.client.messages.create(model=self.model, max_tokens=300,
                                            messages=[{"role": "user", "content": prompt}],
                                            output_config={"effort": "low"})
            try:
                import ai_usage
                ai_usage.record(r, "seo_pipeline")
            except Exception:
                pass
            u = r.usage
            c = costs.cost(self.model, u.input_tokens, u.output_tokens)
            self.budget.add(c, costs.cost(self.model, costs.estimate_tokens(prompt), 300))
            text = "".join(getattr(b, "text", "") for b in r.content if getattr(b, "type", "") == "text")
            return {"model": self.model, "text": text.strip()[:500]}
        except costs.BudgetExceeded as e:
            return {"model": self.model, "text": f"not asked: {e}"}
        except Exception as e:
            return {"model": self.model, "text": f"not answered: {type(e).__name__}"}
