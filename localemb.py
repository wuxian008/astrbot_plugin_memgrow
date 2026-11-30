# -*- coding: utf-8 -*-
"""可选本地嵌入引擎（零硬依赖）：语义召回不用外部 Embedding Provider。

优先级：fastembed（轻量）→ sentence-transformers。两者都没有则返回 None，
上层自动退回字面召回。模型第一次用会联网下载（约 100MB），之后全本地；
不想下载就把 memory_embed_local_enable 关掉（默认关）。

所有导入都是探测式的：装了就增强，没装静默回退，不破坏「零依赖」承诺。
"""

import os
import threading

MODELS = ("BAAI/bge-small-zh-v1.5", "paraphrase-multilingual-MiniLM-L12-v2")
_FAST_MODEL = "BAAI/bge-small-zh-v1.5"

_lock = threading.RLock()  # 可重入：load_model 会在持锁时探测
_state = {"kind": None, "model": None, "model_name": "", "probed": False,
          "err": ""}


def _probe():
    """探测可用引擎，只跑一次。"""
    with _lock:
        if _state["probed"]:
            return
        _state["probed"] = True
        try:
            from fastembed import TextEmbedding  # noqa: F401
            _state["kind"] = "fastembed"
            return
        except Exception:
            pass
        try:
            from sentence_transformers import SentenceTransformer  # noqa: F401
            _state["kind"] = "sentence-transformers"
            return
        except Exception:
            pass


def is_android_proot() -> bool:
    """粗探测 Android / proot 环境（本地 onnxruntime 在这些环境不稳定）。"""
    try:
        if os.environ.get("ANDROID_ROOT") or os.environ.get("ANDROID_DATA"):
            return True
        for p in ("/system/build.prop", "/system/bin/app_process",
                  "/dev/binder", "/dev/ashmem"):
            try:
                if os.path.exists(p):
                    return True
            except Exception:
                continue
    except Exception:
        pass
    return False


def engine_kind() -> str:
    _probe()
    return _state["kind"] or ""


def load_model(model_name: str = "", threads: int = 2):
    """懒加载单例模型；失败返回 None（不抛）。

    threads：显式限制 onnxruntime 线程数。手机/proot 环境下线程开太多
    容易触发原生崩溃或内存尖峰，默认 2。
    """
    name = (model_name or "").strip() or MODELS[0]
    with _lock:
        if _state["model"] is not None and _state["model_name"] == name:
            return _state["model"]
        _probe()
        if not _state["kind"]:
            return None
        try:
            if _state["kind"] == "fastembed":
                from fastembed import TextEmbedding
                kw = {}
                try:
                    if threads and int(threads) > 0:
                        kw["threads"] = int(threads)
                except Exception:
                    pass

                def _build(**extra):
                    try:
                        return TextEmbedding(name, local_files_only=True, **extra)
                    except TypeError:
                        return TextEmbedding(name, local_files_only=True)
                    except Exception:
                        try:
                            return TextEmbedding(name, **extra)
                        except TypeError:
                            return TextEmbedding(name)

                _state["model"] = _build(**kw)
            else:
                from sentence_transformers import SentenceTransformer
                _state["model"] = SentenceTransformer(name)
            _state["model_name"] = name
            _state["err"] = ""
            return _state["model"]
        except Exception as e:
            _state["err"] = str(e)[:200]
            _state["model"] = None
            return None


def model_meta() -> str:
    """用于识别向量归属：换了引擎/模型要清空旧向量重算。"""
    kind = engine_kind()
    if not kind:
        return ""
    return f"local:{kind}:{_state['model_name'] or MODELS[0]}"


def embed_texts(model, texts, dim: int = 512) -> list:
    """批量编码；任何异常都返回空列表（上层退回字面召回）。"""
    if model is None or not texts:
        return []
    try:
        kind = engine_kind()
        if kind == "fastembed":
            out = list(model.embed(texts))
        else:
            out = model.encode(list(texts), normalize_embeddings=True).tolist()
        return [list(map(float, v))[:dim] for v in out]
    except Exception:
        return []


def last_error() -> str:
    return _state["err"]
