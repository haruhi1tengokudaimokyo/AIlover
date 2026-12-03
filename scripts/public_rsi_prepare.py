"""Fetch a hash-verified upstream IFEval snapshot and isolated checker dependencies."""
import argparse
import hashlib
from pathlib import Path
import subprocess
import sys
from urllib.request import urlopen
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
EVAL = ROOT / "backend" / "evaluations"
TARGET = EVAL / "public-rsi-source"
COMMIT = "e6890f85757dd84e27ca6df2dd30651dafad28e0"
REPO = f"https://raw.githubusercontent.com/google-research/google-research/{COMMIT}/"
ASSETS = {
    "evaluation_lib.py":"35decc06000718487f44d7deafa6d3f48a8ec0886281edf40162c0265b7d248c",
    "instructions.py":"60e086f5342a03ce8e18b64bbcccf86308f523c08aa826707a562150a52f3edf",
    "instructions_registry.py":"ec92d72c264f6d906978613085db262356174300370a3fffe6fefd5969ce9cfc",
    "instructions_util.py":"a73797261eee5bf447e279d82a2b700b1bdd3cb1193412dbab1270a85832bc6b",
    "data/input_data.jsonl":"67ffeee0fcb87c317c5b08a2de85557b4a7e96ada6178aa645b4954fe4b53d49",
    "data/input_response_data_gpt4_20231107_145030.jsonl":"0cff1d1469b774e80296bee20ca696894df35f3c6d6539f2c886d67c07599dcb",
    "README.md":"fef3c44408e4b39837af345095ccce7da798853fd60ea94a1de63afa9d3d67b3",
    "requirements.txt":"1b1716c9ac21b9cc2bd0d7354ed8f7b6982ccf35598529601a7c08508acec94a",
}

def fetch(url, name, checksum, directory=TARGET):
    path = directory / name
    if not path.exists() or hashlib.sha256(path.read_bytes()).hexdigest() != checksum:
        with urlopen(url, timeout=90) as response:
            data = response.read()
        if hashlib.sha256(data).hexdigest() != checksum:
            raise ValueError(f"Upstream checksum mismatch for {name}")
        path.write_bytes(data)
    return path

def prepare_chinese():
    dst = EVAL / "public-rsi-multi-if"
    dst.mkdir(parents=True, exist_ok=True)
    github = "https://raw.githubusercontent.com/facebookresearch/Multi-IF/1cdb53ed18499ad729e0766e5d3099dd5344406f/"
    hub = "https://huggingface.co/datasets/facebook/Multi-IF/resolve/0ab97ce0b45c7f57772e8ba2ac1616f4b00bd3aa/"
    for name,digest in {
        "ifeval.py":"61a56d4510a0b8cbacc511d50d4707d20ff72e521d02e29a2898dec69a5507b2",
        "metrics.py":"3aa15edc8e5f6d2f92abe0ec7ae12e9568ed6aadd1f82efc7805808fef76dc2b",
        "LICENSE":"600cc67cc4cb2f5ea317dcfc687ad1c74dc4bec8782bbe9db0afd83513b935b7",
        "README.md":"6e75ce9ca552b67fe2496d72bbfc5f3224cc69bb1710e60680c0822c1182af9b",
    }.items():
        fetch(github+name,name,digest,dst)
    fetch(hub+"multiIF_20241018.csv","dataset.csv","6c588af031fe67b17c535b9ba0ccc14a1b9d77b4faf88c294f83aaa5a3000018",dst)
    fetch(hub+"README.md","dataset_card.md","edbd9522d290dba31897622d4499c2734c5204cc50f31dfb5690514ea953ef0c",dst)
    subprocess.run([sys.executable,"-m","pip","install","--target",str(EVAL/"public-rsi-multi-deps"),
                    "pythainlp==5.1.2","emoji==2.15.0","pandas==2.3.3","scipy==1.16.3","numpy==2.3.5"],check=True)

def main():
    parser = argparse.ArgumentParser(__doc__)
    parser.add_argument("--include-zh",action="store_true")
    args = parser.parse_args()
    TARGET.mkdir(parents=True, exist_ok=True)
    for relative, digest in ASSETS.items():
        fetch(REPO+"instruction_following_eval/"+relative, Path(relative).name, digest)
    fetch("https://raw.githubusercontent.com/google-research/google-research/066e1eda43f4785922e3994e95429e496080231f/instruction_following_eval/data/input_data.jsonl",
          "input_data_20231127.jsonl","86ea91641ee9e6b891330f3f019e82c481abddbdea5945106df1dfe59757fbc2")
    fetch(REPO+"LICENSE", "LICENSE", "cfc7749b96f63bd31c3c42b5c471bf756814053e847c10f3eb003417bc523d30")
    archive = fetch("https://raw.githubusercontent.com/nltk/nltk_data/gh-pages/packages/tokenizers/punkt_tab.zip",
                    "punkt_tab.zip", "e57f64187974277726a3417ca6f181ec5403676c717672eef6a748a7b20e0106")
    with ZipFile(archive) as zipped:
        for member in zipped.namelist():
            if member.startswith("punkt_tab/english/") and ".." not in Path(member).parts:
                zipped.extract(member, TARGET/"nltk_data"/"tokenizers")
    (TARGET/"commit.txt").write_text(COMMIT, encoding="utf-8")
    subprocess.run([sys.executable, "-m", "pip", "install", "--target", str(EVAL/"public-rsi-deps"),
                    "nltk==3.9.2", "immutabledict==4.2.2", "langdetect==1.0.9", "absl-py==2.3.1"],check=True)
    if args.include_zh:
        prepare_chinese()

if __name__ == "__main__":
    main()
