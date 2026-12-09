"""Offline M2M100 draft translations, never a publication approval."""
import argparse
from collections import Counter
from datetime import datetime,timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import unicodedata

STACK=Path.home()/"ct-ai/free-stack/translation"
MODEL=STACK/"model"
REVISION="645286f77168c1c18d75c1b3274c062eca6eca7b"
MODEL_SHA="d8f7c76ed2a5e0822be39f0a4f95a55eb19c78f4593ce609e2edbc2aea4d380a"
SAMPLES={"en":"Episode 10 will be released on December 16.",
         "zh":"第10集将于12月16日播出。",
         "ja":"第10話は12月16日に放送されます。"}

def language(text,source=""):
    # Mixed-language titles and Han-only Japanese cannot always be identified.
    if re.search(r"[\u3040-\u30ff]",text):return "ja"
    if re.search(r"[\u4e00-\u9fff]",text):
        if re.search(r"腾讯|动漫|预告|bilibili|tencent|donghua",text+" "+source,re.I):return "zh"
        return None
    if re.search(r"[\u0900-\u097f]",text):
        return "hi" if re.search(r"\bhindi\b",source,re.I) else None
    if re.search(r"[\u0b80-\u0bff]",text):return "ta"
    if re.search(r"[A-Za-z]",text) and re.search(r"\b(the|a|an|episode|season|launches|premiere|trailer|reveals|announces|new|on|will)\b",text,re.I):return "en"
    return None

def numbers(text):
    text=unicodedata.normalize("NFKC",text)
    return Counter(int("".join(str(unicodedata.decimal(c)) for c in s)) for s in re.findall(r"\d+",text))

def quality(source,target):
    flags=[]
    if not isinstance(target,str) or not re.search(r"[\u0b80-\u0bff]",target):flags.append("no_tamil")
    if numbers(source)!=numbers(target):flags.append("number_mismatch")
    if not target.strip() or len(target)>600:flags.append("length")
    if re.search(r"https?://",target) and not re.search(r"https?://",source):flags.append("unexpected_url")
    return flags

class Translator:
    def __init__(self):
        import ctranslate2
        import sentencepiece
        with (MODEL/"model.bin").open("rb") as f:
            if hashlib.file_digest(f,"sha256").hexdigest()!=MODEL_SHA:
                raise ValueError("Model checksum mismatch")
        self.sp=sentencepiece.SentencePieceProcessor(model_file=str(MODEL/"sentencepiece.bpe.model"))
        self.engine=ctranslate2.Translator(str(MODEL),device="cpu",compute_type="int8",inter_threads=1,intra_threads=2)
    def translate(self,text,lang):
        if lang=="ta":return text
        if lang not in {"en","zh","ja","hi"} or len(text)>500 or not text.strip():
            raise ValueError("Unsupported input")
        pieces=self.sp.encode(text,out_type=str)
        if len(pieces)>180:raise ValueError("Input token limit")
        result=self.engine.translate_batch([["__"+lang+"__"]+pieces+["</s>"]],
            target_prefix=[["__ta__"]],beam_size=3,max_decoding_length=192)
        tokens=result[0].hypotheses[0]
        if tokens and tokens[0]=="__ta__":tokens=tokens[1:]
        return self.sp.decode([t for t in tokens if t not in {"</s>","<s>","<pad>"}]).strip()

def save(path,data):
    tmp=path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    tmp.replace(path)

def run(live):
    report={"model":"M2M100_418M_CT2_INT8","revision":REVISION,
            "checked_at":datetime.now(timezone.utc).isoformat(),"publish_approved":False,
            "paid_ai_api":False,"status":"hold","samples":[],"drafts":[]}
    try:
        engine=Translator()
        for lang,text in SAMPLES.items():
            out=engine.translate(text,lang)
            report["samples"].append({"language":lang,"source":text,"draft":out,"flags":quality(text,out)})
        report["status"]="technical_smoke_pass" if all(not x["flags"] for x in report["samples"]) else "hold_sample_quality"
        dbpath=live/"data/v14_news.sqlite3"
        if dbpath.is_file() and report["status"]=="technical_smoke_pass":
            with sqlite3.connect(dbpath.resolve().as_uri()+"?mode=ro",uri=True,timeout=5) as db:
                rows=db.execute("""SELECT DISTINCT i.source_link,i.headline,i.source
                  FROM items i JOIN jobs j USING(source_link)
                  WHERE j.status='preparation_failed' ORDER BY i.published_at DESC LIMIT 20""").fetchall()
            for link,headline,source in rows:
                lang=language(headline,source)
                row={"source_link":link,"source_headline":headline,"source_language":lang,"publish_approved":False}
                try:
                    if not lang:raise ValueError("Ambiguous language")
                    out=engine.translate(headline,lang)
                    flags=quality(headline,out)
                    row.update(draft=out,flags=flags,status="hold_quality" if flags else "draft_only")
                except (ValueError,RuntimeError) as exc:
                    row.update(status="hold_translation",error_type=type(exc).__name__)
                report["drafts"].append(row)
    except (OSError,ValueError,RuntimeError,ImportError,sqlite3.Error) as exc:
        report.update(status="hold_engine",error_type=type(exc).__name__)
    save(STACK/"translation-report.json",report)
    print(json.dumps({"status":report["status"],"drafts":len(report["drafts"]),"report":str(STACK/"translation-report.json"),"publish_approved":False}))
    return 0 if report["status"]=="technical_smoke_pass" else 1

if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("--live",type=Path)
    p.add_argument("--self-test",action="store_true")
    a=p.parse_args()
    if a.self_test:
        assert language(SAMPLES["ja"])=="ja"
        assert language("EP10 Preview 预告 | 腾讯视频")=="zh"
        assert language("漢字") is None
        assert language(SAMPLES["en"])=="en"
        assert not quality("Episode 10","எபிசோடு 10")
        assert "number_mismatch" in quality("Episode 10","எபிசோடு 11")
        assert "no_tamil" in quality("Episode 10","Episode 10")
        print("TRANSLATION_GUARDS_PASS")
    elif a.live:
        raise SystemExit(run(a.live))
    else:p.error("--live or --self-test required")
