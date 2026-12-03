"""Replay archived role turns and compare the old and corrected chat history assembly."""
import hashlib
import json
import os
from pathlib import Path
import sys
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]


def main():
    sys.path.insert(0,str(ROOT/"backend"))
    os.environ.setdefault("DJANGO_SETTINGS_MODULE","backend.settings")
    import django
    django.setup()
    from django.contrib.auth.models import User
    from langchain_core.messages import HumanMessage,SystemMessage
    from web.documents.utils.evaluation_store import isolated_store
    from web.models.character import Character
    from web.models.friend import Friend,Message
    from web.models.user import UserProfile
    from web.views.friend.message.chat.chat import add_recent_messages,add_system_prompt
    from web.views.friend.message.memory.structured import enqueue,process_job

    previous = ROOT/"backend/evaluations/reply-methods-20261120.json"
    raw = previous.read_bytes()
    data = json.loads(raw)
    turns = []
    with isolated_store(),patch.dict(os.environ,{"ROLEPLAY_RAG_MODE":"off","MEMORY_MODE":"structured"}):
        profile = UserProfile.objects.create(user=User.objects.create_user(username="history-audit"))
        roles = {}
        for stage in ("screening","holdout"):
            for case in data[stage+"_cases"]:
                slug = case["slug"]
                if slug not in roles:
                    card = json.loads((ROOT/"backend/seed_cards"/f"{slug}.json").read_text("utf-8"))
                    roles[slug] = Character.objects.create(author=profile,**{f:card[f] for f in ("name","slug","profile","greeting")})
                friend = Friend.objects.create(me=profile,character=roles[slug])
                with patch.dict(os.environ,{"ROLEPLAY_IDENTITY_MODE":case.get("identity_mode","real_user")}):
                    for index,text in enumerate(case["messages"]):
                        current = HumanMessage(text)
                        web = add_recent_messages({"messages":[SystemMessage(""),current]},friend)
                        corrected = add_recent_messages({"messages":[current]},friend)
                        if corrected["messages"] != web["messages"][1:]:
                            raise AssertionError("History differs between entry points")
                        original = {"messages":[current,*corrected["messages"]]}
                        def render(state):
                            messages = add_system_prompt(state,friend,text)["messages"]
                            return [(m.type,m.content) for m in messages]
                        old,new,production = render(original),render(corrected),render(web)
                        raw_reply = data[stage]["deployed"]["replies"][case["id"]][index]
                        assert raw_reply["用户"]==text
                        turns.append({"stage":stage,"case":case["id"],"turn":index+1,
                                      "corrected_equals_web":new==production,"old_equals_web":old==production,
                                      "extra_message_only":old[:1]+old[2:]==new and old[1]==("human",text)})
                        if "生成错误" not in raw_reply:
                            saved = Message.objects.create(friend=friend,user_message=text,output=raw_reply["回复"],input="")
                            job = enqueue(saved)
                            if job and not process_job(job.pk):
                                raise RuntimeError("Could not reconstruct memory state")
                            friend.refresh_from_db()
    result = {"source_sha256":hashlib.sha256(raw).hexdigest(),"total":len(turns),
              **{k:sum(r[k] for r in turns) for k in ("corrected_equals_web","old_equals_web","extra_message_only")},
              "rows":turns}
    (previous.parent/"history-replay-20261202.json").write_text(json.dumps(result,indent=2),encoding="utf-8")
    print({k:v for k,v in result.items() if k!="rows"})


if __name__=="__main__":
    main()
