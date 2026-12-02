import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Event

from .progress import Measure, emit, parse_measure
from .runtime import Cancelled, StudyError, check_cancel, command, digest, json_bytes, key
from .workspace import Workspace

ASR = "whisper-tiny"
MT = "m2m100-int8"
MT_FILES = ("model.bin", "config.json", "shared_vocabulary.json", "sentencepiece.bpe.model")


def models_dir() -> Path | None:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent / "models"
    return None


def model(name: str) -> Path | None:
    root = models_dir()
    path = root / name if root is not None else None
    return path if path is not None and path.is_dir() else None


def language_code(tag: str) -> str | None:
    primary = tag.lower().split("-")[0]
    return primary if primary not in {"auto", "und"} and not (
        primary == "zh" and tag.lower() in {"zh-hant", "zh-tw", "zh-hk", "zh-mo"}
    ) else None


def supplement(workspace: Workspace, units: list[dict], translations: list[dict],
               source: str, target: str, folder: Path, cancel: Event, progress: Measure | None = None) -> list[str]:
    pending = [i for i, value in enumerate(translations) if value["status"] != "available"]
    if not pending:
        return []
    source_code, target_code = language_code(source), language_code(target)
    if source_code is None or target_code is None:
        return ["基础翻译需要明确原文语言，且不支持指定输出繁体中文；可选用本地 Ollama。"]

    warnings = []
    try:
        signature = key("m2m100-v1", [digest(folder / name, cancel) for name in MT_FILES])
        keys = {}
        for i in pending:
            cache_key = key(signature, source_code, target_code, units[i]["source_text"])
            row = workspace.database.execute("SELECT data FROM translations WHERE key=?", (cache_key,)).fetchone()
            if row:
                translations[i] = json.loads(row[0])
            else:
                keys[i] = cache_key
        if not keys:
            if progress is not None:
                progress(len(pending), len(pending))
            return []
        with TemporaryDirectory(prefix="videostudy-translate-") as directory:
            inputs = Path(directory) / "input.json"
            outputs = Path(directory) / "output.json"
            inputs.write_bytes(json_bytes([units[i]["source_text"] for i in keys]))
            args = [sys.executable]
            if not getattr(sys, "frozen", False):
                args += ["-m", "video2corpus"]
            def report(done: int, _total: int | None) -> None:
                if progress is not None:
                    progress(len(pending) - len(keys) + done, len(pending))

            command([*args, "_bundled_translate", str(folder), source_code, target_code, str(inputs), str(outputs)],
                    cancel, "内置翻译失败", on_line=parse_measure(report if progress is not None else None))
            values = json.loads(outputs.read_bytes())
        if not isinstance(values, list) or len(values) != len(keys):
            raise StudyError("内置翻译未返回预期数量的结果")
        check_cancel(cancel)
        with workspace.database:
            for (i, cache_key), text in zip(keys.items(), values, strict=True):
                if isinstance(text, str) and text.strip():
                    value = {"status": "available", "text": text.strip(), "source": "bundled",
                             "model": MT, "model_digest": signature}
                    translations[i] = value
                    workspace.database.execute("INSERT OR REPLACE INTO translations VALUES (?,?)",
                                               (cache_key, json_bytes(value)))
                else:
                    translations[i] = {"status": "failed", "text": None}
    except Cancelled:
        raise
    except (OSError, ValueError, StudyError) as error:
        warnings.append(f"基础翻译未完成，已保留原文与可用译文：{error}")
    return warnings


def worker(folder: str, source: str, target: str, inputs: str, outputs: str) -> None:
    try:
        from ctranslate2 import Translator
        from sentencepiece import SentencePieceProcessor
    except ImportError as error:
        raise StudyError("Missing embedded translation runtime") from error
    location = Path(folder)
    vocabulary = set(json.loads((location / "shared_vocabulary.json").read_bytes()))
    source_token, target_token = f"__{source}__", f"__{target}__"
    if source_token not in vocabulary or target_token not in vocabulary:
        raise StudyError("当前语种不在内置翻译模型的支持范围；可指定译文字幕或用本地 Ollama。")
    tokenizer = SentencePieceProcessor(model_file=str(location / "sentencepiece.bpe.model"))
    engine = Translator(folder, device="cpu", compute_type="int8")
    texts = json.loads(Path(inputs).read_bytes())
    output = []
    emit(0, len(texts))
    for offset in range(0, len(texts), 8):
        batch = [[source_token, *tokenizer.encode(text, out_type=str), "</s>"] for text in texts[offset:offset + 8]]
        for tokens, result in zip(batch, engine.translate_batch(
            batch, target_prefix=[[target_token] for _ in batch], beam_size=3,
            max_input_length=1024, max_decoding_length=300,
        ), strict=True):
            words = result.hypotheses[0]
            if len(tokens) > 1024 or len(words) >= 300 or not words or words[0] != target_token:
                output.append(None)
            else:
                output.append(tokenizer.decode(words[1:]))
        emit(len(output), len(texts))
    Path(outputs).write_bytes(json_bytes(output))
