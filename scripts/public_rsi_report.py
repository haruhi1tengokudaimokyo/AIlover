"""Summarize completed archived trials without using an API."""
import csv
import json
import re
import statistics
from pathlib import Path

EVAL = Path(__file__).resolve().parents[1]/"backend"/"evaluations"
EN = EVAL/"public-rsi-20261202"
GUARD = EVAL/"public-rsi-guarded-20261202"
ZH = EVAL/"public-rsi-zh-20261202"
def load(path):
    return json.loads(path.read_text("utf-8"))
def records(folder):
    return list(map(json.loads,(folder/"responses.jsonl").read_text("utf-8").splitlines()))
def pct(x):
    return f"{100*x:.1f}%"
def ratio(n,d):
    return f"{n}/{d}（{pct(n/d)}）"
def paired(comp):
    lo,hi=comp["bootstrap_95"]
    return (f"改善 {comp['wins']} 题，退步 {comp['losses']} 题，持平 {comp['ties']} 题。"
            f"净变化 {100*comp['difference']:+.1f} 个百分点，按题自助法 95% 区间 [{100*lo:+.1f}, {100*hi:+.1f}]，"
            f"双侧精确 McNemar p={comp['exact_mcnemar_two_sided']:.3f}。")

def main():
    e,g,z=[load(d/"summary.json") for d in (EN,GUARD,ZH)]
    original_words=load(EN/"policies.json")
    guarded=load(GUARD/"policies.json")
    fixed_offline=guarded["guard_fixed"]["accepted"]["usage"]["total_tokens"]+sum(x["usage"]["total_tokens"] for x in guarded["guard_fixed"]["rejected"])
    meta_offline=sum(x["usage"]["total_tokens"] for name in ("optimizer","guard_meta") for x in [guarded[name]["accepted"],*guarded[name]["rejected"]])
    rows=records(EN)+records(GUARD)
    zrows=records(ZH)
    hold=set(load(EN/"protocol.json")["heldout"])
    zh_ids=load(ZH/"protocol.json")["conversations"]
    names={"direct":"直接回答","fixed":"固定复核","r1":"反思一代","r2_fixed":"固定优化器二代（原始）",
           "r2_meta":"自改优化器二代（原始）","guard_fixed":"固定优化器二代（类型校验）","guard_meta":"自改优化器二代（类型校验）"}
    records_map={(r["key"],r["stage"]):r for r in rows}
    contaminated=[records_map[k,"r2_meta"] for k in hold if re.search(r"messi|lionel",records_map[k,"r2_meta"]["text"],re.I)]
    zmap={(r["key"],r["turn"],r["stage"]):r for r in zrows}
    generated=[*original_words.values(),*(x for p in guarded.values() for x in [p["accepted"],*p["rejected"]])]
    reference=load(EN/"author-reference-replay.json")["archive_20231127"]
    format_results=load(EVAL/"public-rsi-format-20261202"/"summary.json")
    calls=len(rows)+len(zrows)+len(generated)
    total_tokens=sum(x["usage"]["total_tokens"] for x in rows+zrows+generated)
    lines=[
        "# 无训练指令遵从实验",
        "",
        f"模型为硅基流动的 Qwen/Qwen3-30B-A3B-Instruct-2507。英文、中文和策略生成共记录 {calls} 次成功调用，"
        f"供应商返回的用量合计 {total_tokens:,} tokens。重试次数另存于每条记录。所有回复均通过原作者代码二次离线复算。",
        "",
        "## 英文 IFEval",
        "",
        "从 541 道公开原题中用固定种子打乱顺序，剔除一题急性中毒场景后，前 12 题用于开发，再取 48 题留出。"
        "推理时模型只看到自然语言题目和相应分支的草稿。评分使用 Google 的严格指标，一道题须满足所有可验证约束才计作通过。"
        "七种策略共享同题首次回答，每条复核路径生成一次修订。表中 token 和耗时包含实际使用的一次或两次调用，耗时为请求墙钟时间之和的中位数。",
        "",
        f"评分器校准采用论文作者发布的 GPT-4 历史回答和 2023-11-27 的配套题面。严格整题 {reference['prompts_pass']}/{reference['prompts']} = 76.89%，"
        f"逐约束 {reference['instructions_pass']}/{reference['instructions']} = 83.57%，与论文表 3 相符。"
        "当前版有一道题修正了占位符数量，它未入本次 48 题保留集。历史回答在同 48 道题通过 31 题。[论文表 3](https://arxiv.org/html/2311.07911v1) · [官方版本修正](https://github.com/google-research/google-research/commit/26d8ccdab6fec61b5c83ad6327ea8bda9e580288)",
        "",
        "| 方法 | 整题通过 | 单条约束通过 | 每题平均 tokens | 每题耗时中位数 |",
        "|---|---:|---:|---:|---:|",
    ]
    for s in names:
        m=(g if s.startswith("guard") else e)["heldout"]["metrics"][s]
        chains=[[records_map[k,"direct"]]+([records_map[k,s]] if s!="direct" else []) for k in hold]
        avg=statistics.mean(sum(x["usage"]["total_tokens"] for x in chain) for chain in chains)
        med=statistics.median(sum(x["latency_s"] for x in chain) for chain in chains)
        lines.append(f"| {names[s]} | {ratio(m['prompts_pass'],m['prompts'])} | {ratio(m['instructions_pass'],m['instructions'])} | {avg:.0f} | {med:.1f} 秒 |")
    lines+=["","原协议主要比较，自改优化器二代相对固定优化器二代。"+paired(e["heldout"]["comparisons"]["r2_fixed vs r2_meta"]),
            "","追加的类型校验对照，自改优化器相对固定优化器。"+paired(g["heldout"]["paired"]["guard_fixed vs guard_meta"]),
            "","固定复核相对一次回答。"+paired(e["heldout"]["comparisons"]["direct vs fixed"]),
            "","### 策略演化发生了什么","",
            "固定复核的开发失败交给模型生成第一代复核提示；模型再读第一代开发结果，用固定优化提示生成第二代。"
            "另一条分支还让模型读两代开发轨迹，自行改写负责生成策略的提示，再用它生成候选策略。原始实验的第一代、固定二代、改写后的优化提示逐字相同。"
            "随后模型把开发题中的梅西履历写成 JSON，当成了新策略。原定五组仍完整测试，重复提示产生的两组独立采样也展示了输出随机性。",
            "",
            f"48 道保留题的题面均没有 Messi 或 Lionel。原始自改分支有 {len(contaminated)} 条回答出现这些名字，其中 {sum(all(x['checks']) for x in contaminated)} 条仍通过官方全部格式约束。"
            "例如第 13 题要求用 JSON 讲纽约展望公园的历史，模型交出梅西履历的 JSON，严格检查仍判整题通过。"
            "这个实例说明，即便完全复现官方评分，也要独立测量回答相关性。",
            "",
            "对相同父草稿、逐字相同修订指令和温度的第一代与固定二代重复调用，48 道保留题中有 "
            +str(sum(all(records_map[k,"r1"]["checks"]) != all(records_map[k,"r2_fixed"]["checks"]) for k in hold))
            +" 道整题通过状态改变。这给相近方法之间的小分差提供了同条件波动的参照。",
            "",
            "发现上述问题时尚未查看任何留出组汇总分数。追加实验固定同一个英文一代父策略，"
            "对固定/自改两个优化器都只提供开发集各约束成功失败计数，要求返回指定类型的 JSON，拒收逐字复制父提示和缺少基本角色词汇的候选。"
            "这些检查限于文本结构；人工阅读发现，受检固定分支把 JSON 要求推广到所有回答，受检自改分支末尾夹入了生成策略的指令。"
            "两个候选都按原样冻结和评测。两个英文试验复用同一保留集，追加比较属探索性分析。"]
    lines+=["",f"受检固定分支使用 {fixed_offline:,} 个离线 tokens。元分支使用 {meta_offline:,} 个离线 tokens，"
            f"含改写优化器和 {len(guarded['guard_meta']['rejected'])} 次未通过文本检查的候选生成。两者使用的第一代父提示相同。"]
    lines+=["","### 零额外模型调用的格式修复","",
            "额外试验用四条可读规则识别用户明说的大小写、外层引号和禁用逗号，跳过要求 JSON、代码或逐字复述的请求。"
            "该方法在查看直接回复和固定复核的差异后设计。独立核查取公开的 GPT-4 历史回复，排除上述全部 60 个题号及一条急性中毒题，余下 480 个题号。"
            "评分校准时曾计算过历史数据整体分数；规则设计未读取这 480 条的逐条得失。额外生成调用为零。","",
            "| 样本 | 适用 | 确实改动 | 整题通过，修复前 → 后 | 约束通过，修复前 → 后 |","|---|---:|---:|---:|---:|"]
    for key,label in (("qwen_heldout_retrospective","Qwen 48 题，探索性复用"),("archived_gpt4_disjoint","GPT-4 历史回复，480 个独立题号")):
        f=format_results[key]
        lines.append(f"| {label} | {f['eligible']} | {f['changed']} | {f['before_prompts']} → {f['after_prompts']} | {f['before_instructions']} → {f['after_instructions']} |")
    lines+=["","历史回复上的配对结果。"+paired(format_results["archived_gpt4_disjoint"]["paired"])+"这些分数没有测量编辑后语义和原作风格。"]
    lines+=["","## 中文 Multi-IF 零样本迁移","",
            "从 454 条中文三轮对话中，用另一个固定种子抽取 20 个不同原题主题。已排除与英文 60 题同源的题号及被排除的中毒题。"
            "中文分支使用上述两条已冻结的受检策略。三组共享首轮草稿，第二、三轮每组独立生成草稿并传入自己的上一轮最终回复。"
            "Meta 的严格评分器检查每轮累积约束。主要终点是每段对话的第三轮。中文数据生成前已保存协议变更和理由。","",
            "| 方法 | 第 1 轮全部约束 | 第 2 轮全部约束 | 第 3 轮全部约束 | 三轮全过 | 每段完整对话平均 tokens |",
            "|---|---:|---:|---:|---:|---:|"]
    for s in ("direct","guard_fixed","guard_meta"):
        m=[z["by_turn"][str(t)]["metrics"][s] for t in (1,2,3)]
        sums=[]
        for k in zh_ids:
            stages=[zmap[k,t,s] for t in (1,2,3)]
            if s!="direct":
                stages += [zmap[k,1,"direct"],zmap[k,2,s+"_draft"],zmap[k,3,s+"_draft"]]
            sums.append(sum(x["usage"]["total_tokens"] for x in stages))
        cells=[ratio(x["prompts_pass"],x["prompts"]) for x in m]+[ratio(z["all_three_turns_pass"][s],len(zh_ids)),f"{statistics.mean(sums):.0f}"]
        lines.append("| "+names[s]+" | "+" | ".join(cells)+" |")
    lines+=["","第三轮自改优化器相对固定优化器。"+paired(z["by_turn"]["3"]["comparisons"]["guard_fixed vs guard_meta"]),
            "","第三轮自改优化器相对直接回答。"+paired(z["by_turn"]["3"]["comparisons"]["direct vs guard_meta"])]
    with (EVAL/"public-rsi-multi-if"/"dataset.csv").open(encoding="utf-8-sig",newline="") as stream:
        zh_tasks={r["key"]:r for r in csv.DictReader(stream) if r["key"] in zh_ids}
    observed=[]
    for s in ("direct","guard_fixed","guard_meta"):
        checks=0
        missed=0
        for k,r in zh_tasks.items():
            for t in (1,2,3):
                ids=json.loads(r[f"turn_{t}_instruction_id_list"])
                if "punctuation:no_comma" in ids:
                    checks+=1
                    rec=zmap[k,t,s]
                    missed+=int(rec["checks"][ids.index("punctuation:no_comma")] and "，" in rec["text"])
        observed.append(f"{names[s]} {missed}/{checks}")
    lines+=["","### 中文评分器的一处测量盲点","",
            "Meta 的 CommaChecker 使用 ASCII 逗号匹配。字符串含全角中文逗号时，官方禁逗号规则仍可能通过。"
            "对本次明确带禁逗号约束的轮次，统计官方判该约束通过且回答确含全角逗号的次数。每个分母都是受该约束的轮次。"
            +"，".join(observed)+"。这一诊断保留官方主指标，另外暴露它对中文标点的覆盖范围。[固定版本的检查代码](https://github.com/facebookresearch/Multi-IF/blob/1cdb53ed18499ad729e0766e5d3099dd5344406f/ifeval.py#L3268-L3288)",
            "","## 证据边界与复现","",
            "受试单位是题目或完整对话。区间使用 10,000 次按题配对重采样，区间只刻画本次样本的不确定性。"
            "每个题目、方法和策略分支只有一次生成，执行时段与 API 负载可能影响延迟；长度上限相同，实际 token 成本不同。"
            "样本来自公开基准，基础模型的训练重叠未知。任务使用通用系统提示。量表反映明确约束的遵守，中文人格自然度、情绪支持和用户长期偏好还需要独立证据。"
            "每条元分支另有一次优化器生成，受检元分支另有两次格式重试。每种元优化设计只观察了一个随机演化路径，论文可用多个独立优化种子、同离线预算的随机搜索、按主题分组保留，以及真人盲评来检验该机制的稳定性。",
            "",
            "由这批失败可以直接提出可证伪的论文假设：在相同离线 token 预算下，要求候选优化器先对新主题做内容相关性检验，"
            "能否比只核对策略类型的流程更少复制开发题内容，同时维持上一轮用户约束？可预先规定抽样主题互斥、候选审核者不知道方法名，"
            "分别统计无关实体引入率、第三轮约束通过率和盲评偏好。当前实验记录了出现这种错误的实例，没有验证该审核机制的效果。",
            "",
            "从仓库根目录执行下列命令。仅重打分时选用 rescore；全新机器应先运行数据准备脚本并安装项目的 Python 依赖。",
            "","```powershell",
            ".\\.venv\\Scripts\\python.exe scripts/public_rsi_prepare.py --include-zh",
            ".\\.venv\\Scripts\\python.exe scripts/public_rsi_ifeval.py --mode reference",
            ".\\.venv\\Scripts\\python.exe scripts/public_rsi_ifeval.py --mode run --workers 3",
            ".\\.venv\\Scripts\\python.exe scripts/public_rsi_guarded.py --mode run --workers 4",
            ".\\.venv\\Scripts\\python.exe scripts/public_rsi_multi_if.py --mode run --workers 4",
            ".\\.venv\\Scripts\\python.exe scripts/public_rsi_constraints.py",
            ".\\.venv\\Scripts\\python.exe scripts/public_rsi_report.py","```","",
            "## 论文、开源代码与科研技能","",
            "- 实际执行 Google Research 的原题和严格评分函数，提交 e6890f85757dd84e27ca6df2dd30651dafad28e0。代码和数据均标注 Apache-2.0。[IFEval 论文](https://arxiv.org/abs/2311.07911) · [官方实现](https://github.com/google-research/google-research/tree/e6890f85757dd84e27ca6df2dd30651dafad28e0/instruction_following_eval) · [数据许可](https://huggingface.co/datasets/google/IFEval)",
            "- 实际执行 Meta Multi-IF 的 gen_acc_strict 和多语言检查器。代码采用 Apache-2.0，公开数据采用 CC BY-NC 2.0，本次用于研究评测。[论文](https://arxiv.org/abs/2410.15553) · [评分代码](https://github.com/facebookresearch/Multi-IF/tree/1cdb53ed18499ad729e0766e5d3099dd5344406f) · [数据及许可](https://huggingface.co/datasets/facebook/Multi-IF)",
            "- Promptbreeder 启发同时演化任务提示与变异提示。GEPA 的开放源码反思提议器展示了如何由开发轨迹提出新的可读策略。本项目独立实现了简化的受控分支。[Promptbreeder，ICML 2024](https://proceedings.mlr.press/v235/fernando24a.html) · [GEPA 论文](https://arxiv.org/abs/2507.19457) · [GEPA 反思模块，MIT](https://github.com/gepa-ai/gepa/blob/main/src/gepa/proposer/reflective_mutation/reflective_mutation.py)",
            "- Darwin Gödel Machine 通过执行和验证程序改动维护代理档案。本文只将该思想作为区分提示层元优化与程序自我改写的背景。[DGM 论文](https://arxiv.org/abs/2505.22954) · [DGM 开源代码，Apache-2.0](https://github.com/jennyzzt/dgm)",
            "- 使用 K-Dense 的 scientific-critical-thinking 工作流，事前指定主要比较与样本单位，评测时区分度量有效性、样本区间和外推限制。[技能原文，MIT](https://github.com/K-Dense-AI/scientific-agent-skills/blob/main/skills/scientific-critical-thinking/SKILL.md)"]
    (EN/"研究报告.md").write_text("\n".join(lines)+"\n",encoding="utf-8")
    print(f"{calls} successful requests, {total_tokens} tokens")

if __name__=="__main__":
    main()
