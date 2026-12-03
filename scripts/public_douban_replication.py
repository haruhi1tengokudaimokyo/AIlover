"""Repeat the four Douban selector arms on the same 96 fixed project role drafts."""
import argparse
import asyncio
from hashlib import sha256
import json
import os
from statistics import median
import sys
import time

import httpx

import public_douban_bridge as bridge


MODEL = "deepseek-ai/DeepSeek-V3"


async def replicate(source_folder, concurrency, original=False):
    from web.cloud_models import secret
    from web.management.commands.evolve_replies import ResearchModels
    cases = bridge.sample(False)
    manifest = json.loads((source_folder/"protocol.json").read_text("utf-8"))
    if manifest["case_ids"] != [p["id"] for p in cases] or manifest["sha256"] != bridge.CHECKSUM:
        raise ValueError("Different source cases")
    drafts = {}
    for line in (source_folder/"events.jsonl").read_text("utf-8").splitlines():
        row = json.loads(line)
        if row["arm"]=="draft":
            drafts[row["id"]] = row
    if set(drafts)!=set(manifest["case_ids"]):
        raise ValueError("Complete the 96 original character drafts first")
    source_hash = sha256(json.dumps(drafts,sort_keys=True).encode()).hexdigest()
    model = manifest["selector"] if original else MODEL
    protocol = {**manifest,"selector":model,"source_run":source_folder.name,
                "source_drafts_sha256":source_hash,"temperature":0}
    fingerprint = sha256(json.dumps(protocol,sort_keys=True).encode()).hexdigest()[:16]
    directory = source_folder if original else bridge.OUT/("replication-"+fingerprint)
    directory.mkdir(exist_ok=True)
    if not original:
        (directory/"protocol.json").write_text(json.dumps(protocol,indent=2),encoding="utf-8")
    log = directory/"events.jsonl"
    records = {(k,"draft"):v for k,v in drafts.items()}
    for line in log.read_text("utf-8").splitlines() if log.exists() else ():
        r = json.loads(line)
        records[r["id"],r["arm"]] = r
    sem = asyncio.Semaphore(concurrency)
    async with httpx.AsyncClient(base_url="https://api.siliconflow.cn/v1/",timeout=75,trust_env=False,
                                 headers={"Authorization":"Bearer "+secret("SILICONFLOW_API_KEY")}) as client:
        async def choose(p,arm):
            if (p["id"],arm) in records:
                return
            async with sem:
                api = ResearchModels(client)
                start = time.perf_counter()
                from django.core.management.base import CommandError
                for attempt in range(6):
                    try:
                        r = await api.ask(model,bridge.SYSTEM,bridge.data_for(p,arm,drafts[p["id"]]["text"]),0)
                    except CommandError as error:
                        if "HTTP 451" in str(error):
                            choice = None
                            break
                        if "rate_limit" in str(error) and attempt < 5:
                            await asyncio.sleep(min(60,15*(1+attempt)))
                            continue
                        raise
                    choice = r.get("choice")
                    if type(choice) is not int or not 1<=choice<=10:
                        raise ValueError("Invalid choice")
                    choice -= 1
                    break
                row = {"id":p["id"],"arm":arm,"model":model,"choice":choice,
                       "seconds":round(time.perf_counter()-start,3),"usage":api.usage}
                if choice is None:
                    row["failure"]="HTTP 451"
                with log.open("a",encoding="utf-8") as f:
                    f.write(json.dumps(row,ensure_ascii=False)+"\n")
                records[p["id"],arm] = row
        errors = [e for e in await asyncio.gather(*(choose(p,arm) for p in cases for arm in bridge.ARMS),
                                                  return_exceptions=True) if isinstance(e,Exception)]
        if errors:
            raise RuntimeError(f"{len(errors)} incomplete calls: {errors[0]}")
    complete = [p for p in cases if all(records[p["id"],a]["choice"] is not None for a in bridge.ARMS)]
    report = {"manifest":protocol,"run":directory.name,"selector_requests":len(cases)*len(bridge.ARMS),
              "reused_role_drafts":len(cases),"n_complete_paired":len(complete),
              "failures":[r for r in records.values() if "failure" in r],
              "correct_counting_unavailable_as_failure":{a:sum(p["positive"][i] for p in cases
                   if (i:=records[p["id"],a]["choice"]) is not None) for a in bridge.ARMS},
              **bridge.score(complete,records)}
    report["median_serial_draft_plus_selection_s"] = median(
        drafts[p["id"]]["seconds"]+records[p["id"],"speakers_and_draft"]["seconds"] for p in cases)
    target = "report.json" if original else "replication.json"
    (bridge.OUT/target).write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding="utf-8")
    print(report["top1_correct"],report["paired"])


if __name__=="__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-run",required=True)
    parser.add_argument("--concurrency",type=int,default=8)
    parser.add_argument("--original",action="store_true",
                        help="Resume the original selector using its existing drafts and original vote log.")
    args=parser.parse_args()
    if args.concurrency < 1:
        parser.error("--concurrency must be positive")
    sys.path.insert(0,str(bridge.ROOT/"backend"))
    os.environ.setdefault("DJANGO_SETTINGS_MODULE","backend.settings")
    import django
    django.setup()
    asyncio.run(replicate(bridge.OUT/args.source_run,args.concurrency,args.original))
