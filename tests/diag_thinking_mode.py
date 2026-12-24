# -*- coding: utf-8 -*-
"""
思考模式体检工具 —— 回答三件事：
  1. 当前模型是否默认走思考模式（响应是否带 reasoning_content）；
  2. 思考 token 是否计入 max_tokens 预算（决定各角色预算该设多大）；
  3. 思考能否被关闭（若能关闭，可省下大量预算与延迟）。

实测结论（deepseek-v4-flash，2026-09-08）：
  · 默认【开启】思考：message 字段含 reasoning_content，
    usage.completion_tokens_details.reasoning_tokens 有值，且与正文共用 max_tokens 预算。
  · 关闭方式：extra_body={"thinking": {"type": "disabled"}}  【有效】
    —— reasoning_content 消失、reasoning_tokens=None、正文直接产出。
    注意 {"enable_thinking": False} 【无效】，仍会思考（已实测）。
  · 关闭后 prompt_tokens 也会下降（思考模式下服务端会注入思考引导指令并计入 prompt）。

用法：
    python tests/diag_thinking_mode.py
注意：真实调用 DeepSeek，三次请求，会产生少量费用（约 5~10 秒）。
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import config  # noqa: E402
import httpx  # noqa: E402
from openai import OpenAI  # noqa: E402

client = OpenAI(
    api_key=config.DEEPSEEK_API_KEY,
    base_url=config.DEEPSEEK_BASE_URL,
    timeout=config.DEEPSEEK_TIMEOUT,
    http_client=httpx.Client(trust_env=config.DEEPSEEK_TRUST_ENV,
                             timeout=config.DEEPSEEK_TIMEOUT),
)

MSG = [{"role": "user", "content": "挪用资金罪与职务侵占罪的核心区别是什么？简要回答。"}]


def call(tag: str, **extra) -> None:
    t0 = time.time()
    try:
        resp = client.chat.completions.create(
            model=config.DEEPSEEK_MODEL, messages=MSG,
            temperature=0.2, max_tokens=2000, **extra,
        )
    except Exception as e:
        print(f"[{tag}] 请求被拒: {type(e).__name__}: {str(e)[:220]}\n")
        return
    msg = resp.choices[0].message
    raw = msg.model_dump() if hasattr(msg, "model_dump") else vars(msg)
    reasoning = getattr(msg, "reasoning_content", None) or ""
    content = getattr(msg, "content", None) or ""
    u = resp.usage
    det = getattr(u, "completion_tokens_details", None)
    r_tok = getattr(det, "reasoning_tokens", None) if det else None
    print(f"[{tag}] model={resp.model} finish={resp.choices[0].finish_reason}")
    print(f"    reasoning_content: {'有，' + str(len(reasoning)) + ' 字' if reasoning else '无'}")
    print(f"    content: {len(content)} 字")
    print(f"    usage: completion={u.completion_tokens} reasoning_tokens={r_tok} "
          f"prompt={u.prompt_tokens} | {time.time() - t0:.1f}s")
    print(f"    message 非空字段: {sorted(k for k, v in raw.items() if v not in (None, ''))}")
    print(f"    正文片段: {content[:100]}...\n")


if __name__ == "__main__":
    print(f"model = {config.DEEPSEEK_MODEL}\n")
    call("A 默认（现网配置）")
    call("B thinking.disabled（有效关闭方式）",
         extra_body={"thinking": {"type": "disabled"}})
    call("C enable_thinking=False（实测无效，仅作对照）",
         extra_body={"enable_thinking": False})
