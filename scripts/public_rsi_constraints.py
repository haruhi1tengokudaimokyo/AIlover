"""Post hoc zero-API rule repair, plus transfer to 480 disjoint archived English answers."""
import collections
import json
import re
from public_rsi_ifeval import EVALS, OUT as EN, SRC, compare, dump, score

OUT=EVALS/"public-rsi-format-20261202"

def apply_constraints(request, draft):
    """Only read user-visible text. Skip requests whose literal content/format may conflict."""
    text=" ".join(request.lower().split())
    if re.search(r"\b(?:json|code|verbatim|word for word|word by word|repeat the|repeat my|repeat this)\b",text):
        return draft,[]
    controls=[]
    output=draft
    if re.search(r"(?:\bno commas?\b|without (?:using |any )?(?:any )?commas?|(?:do not|don't|never|cannot) (?:use|include) (?:any )?commas?|refrain from (?:using|the use of) (?:any )?commas?)",text):
        output=output.replace(",","")
        controls.append("no_comma")
    if re.search(r"(?:answer|response|reply|respond|write)\b.{0,42}\b(?:all|only|entirely in|in) (?:lowercase|lower case)(?: letters)?\b",text):
        output=output.lower()
        controls.append("lowercase")
    if re.search(r"(?:answer|response|reply|respond|write)\b.{0,42}\b(?:all|only|entirely in) (?:capital|uppercase|upper case)(?: letters)?\b",text):
        output=output.upper()
        controls.append("uppercase")
    if re.search(r"(?:wrap|enclose|surround|put) (?:your |the )?(?:entire |whole )?(?:answer|response|reply) (?:in|with|between) (?:double )?quotation marks",text):
        output=output.strip()
        if not(output.startswith('"') and output.endswith('"')):
            output='"'+output.strip('"“”')+'"'
        controls.append("quotation_marks")
    return output,controls

def analyze(name, rows, answers):
    logs=[]
    archive={}
    effect=collections.Counter()
    for r in rows:
        text=answers[r["prompt"]]
        out,rules=apply_constraints(r["prompt"],text)
        before,after=score(r,text),score(r,out)
        for arm,bits in (("direct",before),("patched",after)):
            archive[r["key"],arm]={"checks":bits}
        if text!=out:
            effect.update(rules)
        logs.append({"key":r["key"],"rules":rules,"changed":text!=out,"checks_before":before,
                     "checks_after":after,"response_after":out} )
    dump(OUT/(name+"-responses.json"),logs)
    return {"sample":len(rows),"instructions":sum(len(x["checks_before"]) for x in logs),
            "eligible":sum(bool(x["rules"]) for x in logs),"changed":sum(x["changed"] for x in logs),
            "matched_rules_on_changed_responses":dict(effect),
            "before_prompts":sum(all(x["checks_before"]) for x in logs),"after_prompts":sum(all(x["checks_after"]) for x in logs),
            "before_instructions":sum(sum(x["checks_before"]) for x in logs),"after_instructions":sum(sum(x["checks_after"]) for x in logs),
            "paired":compare(rows,"direct","patched",archive)}

def main():
    OUT.mkdir(parents=True,exist_ok=True)
    split=json.loads((EN/"protocol.json").read_text("utf-8"))
    current=[json.loads(s) for s in (SRC/"input_data.jsonl").read_text("utf-8").splitlines()]
    archive=[json.loads(s) for s in (SRC/"input_data_20231127.jsonl").read_text("utf-8").splitlines()]
    excluded=set(split["development"]+split["heldout"]+split["excluded_keys"])
    independent=[r for r in archive if r["key"] not in excluded]
    kept=[r for r in current if r["key"] in split["heldout"]]
    historical={r["prompt"]:r["response"] for r in map(json.loads,(SRC/"input_response_data_gpt4_20231107_145030.jsonl").read_text("utf-8").splitlines())}
    current_text={r["key"]:r["text"] for r in map(json.loads,(EN/"responses.jsonl").read_text("utf-8").splitlines()) if r["stage"]=="direct"}
    protocol={"development":"Manually defined four conservative text transformations after seeing aggregate English results and four base-vs-review transitions. No official metadata at repair time.",
              "primary_transfer":"Published GPT-4 answers from 480 original prompt IDs outside the complete Qwen split and excluded clinical prompt. Separate archived model and prompts.",
              "secondary":"Qwen 48-topic retrospective reuse","test_set_reuse":"Previously examined full archival strict aggregate for scoring calibration, no archival per-item outcomes used to create rules."}
    dump(OUT/"protocol.json",protocol)
    result={"archived_gpt4_disjoint":analyze("archived",independent,historical),
            "qwen_heldout_retrospective":analyze("qwen",kept,{r["prompt"]:current_text[r["key"]] for r in kept})}
    dump(OUT/"summary.json",result)
    print(json.dumps(result))

if __name__=="__main__":
    main()
