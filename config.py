# -*- coding: utf-8 -*-
"""
集中配置：DeepSeek API、embedding 模型、Chroma 向量库、混合检索、重排、多轮对话等。

安全说明：
  DEEPSEEK_API_KEY 不再明文写在代码里，改为从「环境变量」或「.env 文件」读取。
  .env 已被 .gitignore 忽略，请勿提交；可参考 .env.example 自行创建。
"""
import os
import secrets


# ---------------- 载入 .env（若存在） ----------------
def _load_dotenv(path=".env"):
    """极简 .env 解析（标准库实现，不引入 python-dotenv 依赖）。"""
    if not os.path.exists(path):
        return
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


_load_dotenv()


# ---------------- 路径基准（所有数据/资源路径锚定到项目根，避免 CWD 依赖） ----------------
# BASE_DIR 由本文件位置推导（项目根），resolve_path 把相对路径拼到根目录。
# 这样无论从哪个目录启动（IDE / 子目录 / 系统服务），数据引用都稳定且为相对路径，
# 源码中绝不出现硬编码绝对路径（如 C:/... 或 /Users/...）。
BASE_DIR = os.path.dirname(os.path.abspath(__file__))


def resolve_path(p: str) -> str:
    """相对路径锚定到项目根目录；已为绝对路径则原样返回。"""
    return p if os.path.isabs(p) else os.path.normpath(os.path.join(BASE_DIR, p))


# ---------------- DeepSeek（OpenAI 兼容接口） ----------------
DEEPSEEK_API_KEY = os.getenv("DEEPSEEK_API_KEY", "")
DEEPSEEK_BASE_URL = "https://api.deepseek.com"
DEEPSEEK_MODEL = "deepseek-v4-flash"
# 【重要】这是一个"思考型"模型：默认先产出 reasoning_content 再产出正文，
# 且 reasoning_tokens 与正文【共用同一个 max_tokens 预算】。思考长度无上界、
# 随问题复杂度波动，实测最坏一次吃满 8000 预算导致正文 0 字（finish_reason=length）。
# 因此本项目【全局关闭思考】（LLM_THINKING=False），预算只按正文长度设置即可。
# 若要重新开启，必须同时大幅上调下面各角色预算——否则必然复现截断。
# 需更强推理改 "deepseek-v4-pro"（思考更长，开启时预算要更高）。
DEEPSEEK_TIMEOUT = 600               # 请求超时（秒）；连接/TLS 握手慢时调大
DEEPSEEK_TRUST_ENV = False           # 默认不走系统代理，直连；若必须靠代理访问改为 True


# ---------------- Embedding 模型（与建库/检索保持一致） ----------------
EMBED_MODEL = resolve_path("models/bge-base-zh-v1.5")
# bge 查询侧必须加的指令前缀（官方推荐，用于检索任务）
BGE_QUERY_PREFIX = "为这个句子生成表示以用于检索相关文章："


# ---------------- 数据 / 向量库 ----------------
CHUNKS_PATH = resolve_path("data/processed/criminal_law_chunks.jsonl")
CHROMA_DIR_DEFAULT = resolve_path("data/vector/chroma_db")


def _is_ascii_path(p: str) -> bool:
    return all(ord(ch) < 128 for ch in p)


def _resolve_chroma_dir() -> str:
    """定位 Chroma 持久化目录。库目录路径必须只含 ASCII 字符，且必须是真实磁盘路径。

    实测一（chromadb 1.5.9，2026-12-13）：库目录路径含中文时，HNSW 数据文件
    （data_level0.bin / header.bin / length.bin / link_lists.bin）写不出来，段目录里
    只剩 index_metadata.pickle；下次启动加载即报 "Error loading hnsw index"，
    向量召回整体失效。同一批数据放在纯英文目录下 2505 条全部可精确查回。
    写入累计不足 1000 条（同步阈值）时不会触发落盘，所以小集合看不出这个问题。

    实测二（同日）：%LOCALAPPDATA% 下的目录会被某些运行环境重定向到应用容器内部
    （fsutil hardlink list 显示真实位置在 AppData\\Local\\Packages\\...\\LocalCache\\Local\\...），
    在该环境里建好的库，外部命令行进程完全看不到，报 "Collection [...] does not exist"。
    因此【不使用 %LOCALAPPDATA%】，一律用磁盘上的真实路径。

    优先级：
      1. 环境变量 CHROMA_DIR（相对路径按项目根解析）；
      2. 项目内 data/vector/chroma_db —— 其路径为纯 ASCII 时使用；
      3. 项目路径含非 ASCII 字符时，用项目所在盘的根目录下的 clp_data\\vector\\chroma_db
         （D:\\clp_data\\...，纯 ASCII 且为真实路径）；系统盘根目录作为次选。
    """
    override = os.getenv("CHROMA_DIR", "").strip()
    if override:
        return resolve_path(override)
    if _is_ascii_path(CHROMA_DIR_DEFAULT):
        return CHROMA_DIR_DEFAULT
    candidates = []
    drive, _ = os.path.splitdrive(BASE_DIR)
    if drive:
        candidates.append(os.path.join(drive + os.sep, "clp_data", "vector", "chroma_db"))
    sysdrive = os.getenv("SystemDrive", "C:").strip() or "C:"
    candidates.append(os.path.join(sysdrive + os.sep, "clp_data", "vector", "chroma_db"))
    for c in candidates:
        if _is_ascii_path(c):
            return os.path.normpath(c)
    return CHROMA_DIR_DEFAULT  # 候选全是非 ASCII：只能原样返回，由调用方自行处理


CHROMA_DIR = _resolve_chroma_dir()  # Chroma 持久化目录（无需起服务）
CHROMA_DIR_IS_FALLBACK = os.path.normcase(CHROMA_DIR) != os.path.normcase(CHROMA_DIR_DEFAULT)
COLLECTION = "criminal_law"           # 集合名


# ---------------- 检索/生成参数 ----------------
TOP_K = 5                            # 每次检索召回的法条数
LLM_TEMPERATURE = 0.3
# 未显式指定时的兜底上限（finalize / fallback / query 改写等）。
# max_tokens 是上限而非实际消耗，取 1500 既不影响短回答成本，也足够中长回答。
LLM_MAX_TOKENS = 1500
STREAM = True                        # 答案是否流式输出（逐字返回）

# ---------------- 控辩对抗式多智能体（创新旗舰） ----------------
ADVERSARIAL_ENABLED = True           # 主链路是否启用控辩对抗（retrieval 查条文意图不走）
ADVERSARIAL_MODEL = None             # 控辩/合成专用模型；None 则复用 DEEPSEEK_MODEL（同模型人格化）
ADVERSARIAL_TEMPERATURE = 0.4        # 对抗推演略高温度以激发分歧视角
# 控辩双方各自陈述的结构化输出（思考已全局关闭，2000 足够正文）
ADVERSARIAL_MAX_TOKENS = 2000
ADVERSARIAL_MAX_ROUNDS = 3           # 控辩辩论最大轮次：控方开题后，辩方反驳↔控方反驳回循环，至收敛或达上限停止
ADVERSARIAL_DIVERGENCE_THRESHOLD = 0.3  # 合成裁判给出的分歧度 ≤ 此值即判收敛，提前结束辩论（0=完全收敛，1=严重分歧）


# ---------------- 重排序（Rerank） ----------------
USE_RERANK = True                    # 是否对召回结果再做交叉编码器重排
RERANKER_MODEL = resolve_path("models/bge-reranker-v2-m3")
RERANK_CANDIDATES = 15              # 向量召回多少候选交给 reranker 重排（> TOP_K）


# ---------------- 混合检索（向量 + BM25 稀疏） ----------------
USE_HYBRID = True                    # 是否启用 向量 + BM25 混合检索
FUSION_CANDIDATES = 20              # 向量/BM25 各取多少候选做 RRF 融合（再交 rerank 精排）
RRF_K = 60                           # Reciprocal Rank Fusion 的常数


# ---------------- 多轮对话 ----------------
USE_QUERY_REWRITE = True            # 有历史时，用 LLM 把追问改写成语义独立的检索查询


# ==========================================================================
# 阶段2 新增：MCP 标准工具层（以下均为增量参数，不影响上方既有配置）
# ==========================================================================

# ---------------- MCP Server 元信息 ----------------
MCP_SERVER_NAME = "criminal-law-tools"
MCP_TOOL_VERSION = "1.0.0"           # 工具契约版本，随 Schema 变更递增

# ---------------- 工程化：超时控制（秒） ----------------
MCP_TOOL_TIMEOUT = 10                # READ 类工具默认超时
MCP_RERANK_TIMEOUT = 45              # 含 rerank 的重管线单独放宽（交叉编码器 CPU 冷启动~37s/热~23s）
MCP_EMBED_TIMEOUT = 15               # 单次 query 编码超时

# ---------------- 工程化：调用限流（令牌桶，进程内） ----------------
MCP_RATE_LIMIT_ENABLED = True
MCP_RATE_LIMIT_QPS = 5.0             # 每个工具的稳态速率（次/秒）
MCP_RATE_LIMIT_BURST = 10            # 桶容量，允许的瞬时突发
MCP_RATE_LIMIT_WAIT = 2.0            # 无令牌时最长阻塞等待，超过则返回 RATE_LIMITED

# ---------------- 工程化：结果兜底 / 降级 ----------------
MCP_DEGRADE_ON_ERROR = True          # 子环节失败时降级而非整体报错
MCP_MIN_RESULTS = 1                  # 少于该数量触发兜底补召回
MCP_FALLBACK_TOP_K = 3               # 兜底策略（纯向量）返回条数

# ---------------- 工程化：参数约束边界 ----------------
MCP_MAX_TOP_K = 20                   # top_k 上限，防止恶意大值拖垮服务
MCP_MAX_QUERY_CHARS = 1000           # 查询串最大长度
MCP_SNIPPET_MAX_CHARS = 400          # 返回片段截断长度（0 表示不截断）

# ---------------- 工程化：日志埋点 ----------------
MCP_LOG_LEVEL = "INFO"
MCP_LOG_DIR = "data/logs"            # 相对项目根目录
MCP_LOG_JSON = True                  # 结构化 JSON 行日志，便于接 ELK/Loki
MCP_LOG_PARAM_PREVIEW = 120          # 入参在日志中的截断长度（避免敏感长文本落盘）
MCP_SLOW_CALL_MS = 3000              # 超过该耗时打 WARNING 慢调用告警

# ---------------- BM25 稀疏检索参数 ----------------
BM25_K1 = 1.5
BM25_B = 0.75
BM25_USE_JIEBA = True                # 有 jieba 用 jieba，否则自动降级为字符 n-gram


# ==========================================================================
# 阶段3 新增：LangGraph 多 Agent 工作流编排（增量参数，不影响上方既有配置）
# ==========================================================================

# ---------------- LLM 调用（复用上方 DeepSeek 配置） ----------------
LLM_MOCK = os.getenv("LLM_MOCK", "0") == "1"   # 置 1 走本地假 LLM，用于无网/无密钥时调试图拓扑
LLM_MAX_RETRIES = 3                  # LLM 调用失败的最大重试次数
LLM_RETRY_BASE_DELAY = 1.0           # 指数退避基数（秒）：1s → 2s → 4s
LLM_JSON_REPAIR = True               # JSON 解析失败时尝试提取/修复（去 ``` 包裹、截取花括号）

# 分角色温度：研判/校验要稳，文书可稍活
LLM_TEMPERATURE_ROUTER = 0.0
LLM_TEMPERATURE_ANALYZE = 0.2
LLM_TEMPERATURE_DRAFT = 0.4
LLM_TEMPERATURE_VALIDATE = 0.0

# ---------------- 思考模式（reasoning）开关 ----------------
# 背景：思考 token 与正文共用预算，且思考长度无上界（见 DEEPSEEK_MODEL 处说明）。
# 实测对照（真实 analyze prompt × 3 题，见 tests/diag_analyze_thinking_ab.py）：
#   思考开 → 总 token 5058~10124，耗时 36~78s，其中 1 题因截断输出完全不可用；
#   思考关 → 总 token 2286~3461，耗时 6~11s；
#   两组在 JSON 合法率、8 字段齐全、引用真伪、四要件完整度上【全部持平】，均无伪造引用。
# 结论：本场景关闭思考不损失质量，却换来 -65~76% token 与 -85% 延迟，并消除截断风险。
#
# 关闭方式（已实测有效）：extra_body={"thinking": {"type": "disabled"}}
#   注意 {"enable_thinking": False} 实测无效，模型仍会思考。
LLM_THINKING = False                 # 全局默认：关闭思考
# 按节点 tag 覆盖。validation 是唯一例外，原因见下方实测说明。
# ⚠ 开启思考的角色必须配套足够预算（思考与正文共用 max_tokens），否则必然截断。
LLM_THINKING_BY_ROLE = {"validation": True}

# 分角色输出长度上限
# ⚠ 这些值【只覆盖正文】，前提是思考已关闭（LLM_THINKING=False）。
# 一旦重新开启思考，需按「正文 ×3 + 3000」重新设定，否则必然截断。
# 实测正文峰值（思考关闭时）：analyze ≈ 1400 tokens、draft 更长、其余 < 1000。
LLM_MAX_TOKENS_ROUTER = 300          # 只输出极短 JSON
LLM_MAX_TOKENS_ANALYZE = 3000        # 研判正文最长（四要件比对 + 整改建议 + 量刑参考）
LLM_MAX_TOKENS_DRAFT = 4000          # 文书正文动辄数千字
# 校验官是唯一保留思考的角色，理由（实测 tests/diag_validate_ab.py）：
#   同一份【正确】引用了"第二百零五条 / 第二百零五条之一 / 两个类案案号"的文书，
#   思考关 → 判 fatal「条号与参考法条不符」，输出自相矛盾（承认 article_id 正确仍判不通过），score 30；
#   思考开 → 正确判定通过，score 100、issues 0。
# 校验是"条号 ↔ article_id ↔ 变体 ↔ 类案案号"的多项对应推理，且它是唯一有否决权的角色，
# 误杀比漏判更糟（真实问题会被淹没在噪声里），故此处正确性优先于延迟。
# 预算：实测思考占用 2368~4000+，取 6000 留余量（4000 实测曾截断失败）。
LLM_MAX_TOKENS_VALIDATE = 6000       # 含思考：正文约 1000 + 思考 2368~4000+

# ---------------- Graph 编排 ----------------
GRAPH_NAME = "criminal-law-multi-agent"
GRAPH_RECURSION_LIMIT = 30           # LangGraph 递归上限，防止条件回环失控
GRAPH_ENABLE_CHECKPOINT = True       # 启用 checkpointer（支持多轮续跑 / 中断恢复）

# Checkpointer 类型与持久化文件。
#   CHECKPOINT_TYPE = "sqlite" → SqliteSaver，会话落地到 CHECKPOINT_DB，进程重启/多进程均可续跑（生产可用）
#   CHECKPOINT_TYPE = "memory" → 内存版，仅单机调试，重启即丢全部会话
# 路径经 resolve_path 锚定到项目根，绝对路径原样使用。
CHECKPOINT_TYPE = os.getenv("CHECKPOINT_TYPE", "sqlite").lower()
CHECKPOINT_DB = resolve_path(os.getenv("CHECKPOINT_DB", "data/runtime/checkpoints.sqlite"))

# ---------------- SQLite 并发（全库统一，见 app/storage.py） ----------------
# 本项目所有 SQLite 库（auth / cases / checkpoints）都在 ThreadingHTTPServer 下被
# 多线程并发读写。缺少下面两项配置时，压测必现 "database is locked"：
#   journal_mode=WAL → 读写不互斥，读事务不再阻塞写事务（单写多读）
#   busy_timeout     → 写锁竞争时在超时内自动重试，而非立刻抛 OperationalError
#   synchronous=NORMAL → WAL 下的推荐档位，兼顾耐久性与写入吞吐
SQLITE_JOURNAL_MODE = os.getenv("SQLITE_JOURNAL_MODE", "WAL").upper()
SQLITE_BUSY_TIMEOUT_MS = int(os.getenv("SQLITE_BUSY_TIMEOUT_MS", "5000"))
SQLITE_SYNCHRONOUS = os.getenv("SQLITE_SYNCHRONOUS", "NORMAL").upper()
# 编译 Graph 时预加载 RAG 重型资源（embedder / reranker / Chroma / BM25）。
# 【必须开启】实测：不预热时首个请求内冷加载 bge-base + reranker-v2-m3 需 14s+，
# 直接撑爆 MCP_TOOL_TIMEOUT(10s) 与 MCP_RERANK_TIMEOUT(25s)，
# 触发 3 次重试后仍失败，单次链路耗时高达 260s 且零召回。
GRAPH_WARMUP_ON_BUILD = True

# ---------------- 人工介入（HITL） ----------------
# 是否启用真实中断。True 时命中复核条件会调用 langgraph 的 interrupt() 暂停链路，
# 由前端提交复核意见后用 Command(resume=...) 恢复；
# False 时退化为仅在答案里打一行"需人工复核"的警示（旧行为）。
# 依赖 GRAPH_ENABLE_CHECKPOINT=True，否则中断状态无处保存，节点会自动跳过。
HITL_ENABLED = os.getenv("HITL_ENABLED", "1") in ("1", "true", "True")
# 研判风险等级为 high 时是否强制转人工（法律场景的常见硬要求）
HITL_REVIEW_ON_HIGH_RISK = os.getenv("HITL_ON_HIGH_RISK", "1") in ("1", "true", "True")
# 推给复核人的待审内容预览长度（防止 SSE 单帧过大）
HITL_PREVIEW_CHARS = int(os.getenv("HITL_PREVIEW_CHARS", "1200"))
# 单轮复核最多允许的「修改后重生成」次数（封顶防死循环烧钱）
HITL_MAX_REVISE_ROUNDS = int(os.getenv("HITL_MAX_REVISE_ROUNDS", "3"))
# 修改回环：是否把上一版报告作为"参考现有文稿"回传给模型，
# 让其在保留原有合理内容的前提下做针对性修订，而非盲目重算（避免无关处漂移）。
# 仅在 revision_active（真正的修改回环）时注入，多轮新会话不会误带上一轮的旧报告。
HITL_REVISE_USE_PRIOR_REPORT = os.getenv("HITL_REVISE_USE_PRIOR_REPORT", "1") in ("1", "true", "True")
# 回传的上一版报告截断长度（控制 token 成本，法律意见书通常数千字）
HITL_PRIOR_REPORT_MAX_CHARS = int(os.getenv("HITL_PRIOR_REPORT_MAX_CHARS", "4000"))

# ---------------- 检索质量闸门 ----------------
# 与 item["score"] 同量纲：恒为 [0,1] 的【相关性分】（由 app/rag/pipeline 统一归一化，
# rerank 生效时取交叉编码器概率，未生效时取 RRF 按理论最大值归一化后的值）。
RETRIEVAL_MIN_SCORE = 0.30           # 首条命中低于该分数视为"低置信"
# 未走 rerank（未启用 / 降级）时的置信折扣：RRF 本质是【排名信号】而非相关性概率，
# 即便归一化到 [0,1]，其"第 1 名 = 1.0"也只是相对最优，不代表绝对相关。
# 不打折会让"关掉 rerank 也能拿满分置信"，闸门形同虚设。
RETRIEVAL_NO_RERANK_DISCOUNT = float(os.getenv("RETRIEVAL_NO_RERANK_DISCOUNT", "0.8"))
RETRIEVAL_MIN_RESULTS = 1            # 少于该条数视为"检索无结果"
RETRIEVAL_MAX_RETRY = 2              # 检索失败/低置信时的最大重试（含放宽策略）
RETRIEVAL_WIDEN_TOP_K = 8            # 重试时放宽的召回条数

# ---------------- 校验闸门 ----------------
VALIDATION_MAX_RETRY = 1             # 校验不通过时最多回环重生成几次
VALIDATION_PASS_SCORE = 70           # 校验总分达标线（0~100）
VALIDATION_STRICT_CITATION = True    # 严禁引用未出现在 retrieved_articles 中的法条

# ---------------- 风险闸门 ----------------
RISK_HUMAN_REVIEW = True             # 高风险结论是否标记需人工复核
RISK_LEVELS = ("high", "medium", "low")

# ---------------- 兜底声明（法律合规硬性要求） ----------------
LEGAL_DISCLAIMER = (
    "本回复由 AI 系统基于《中华人民共和国刑法》条文自动生成，"
    "仅供企业合规参考，不构成正式法律意见，不能替代执业律师的专业判断。"
    "具体案件的定性与量刑须以司法机关生效裁判为准。"
)
FALLBACK_ANSWER = (
    "抱歉，本次未能在《中华人民共和国刑法》知识库中检索到与您问题充分匹配的法条依据，"
    "为避免提供不准确的法律信息，系统不作推测性回答。\n\n"
    "建议您：① 补充更具体的案情要素（行为方式、后果、主体身份等）；"
    "② 或直接指明希望查询的法条条号 / 章节范围；③ 重大事项请咨询执业律师。"
)


# ==========================================================================
# 阶段4 新增：RAG 全链路深度优化（增量参数，不影响上方既有配置）
# 目标：在现有基线（BGE 向量 + Chroma + TOP_K=5）上，补齐并开关化以下能力：
#   1) 混合检索 RRF 加权融合（默认等权，可偏置向量/BM25 通道）
#   2) 多轮查询改写（基于对话历史消解指代，生成独立检索 query）
#   3) 重排序得分过滤（rerank 后低于阈值的候选直接淘汰）
#   4) 法条上下文补全（召回结果自动附章节说明 + 相邻法条）
# 全部可调、可一键启停；真实接入由 app.rag.* 与 app.graph.agents.retrieve 消费。
# ==========================================================================

# ---------------- ① 混合检索：RRF 加权（默认等权 1:1） ----------------
# RRF 只用排名、不用原始分数，免疫向量 cosine 与 BM25 分数【量纲不同】的问题。
# 若实测发现某通道更可靠（如法律术语词面重合度高→BM25 更准），可调高其权重偏置。
RRF_VEC_WEIGHT = 1.0     # 向量召回通道在 RRF 融合中的权重
RRF_BM25_WEIGHT = 1.0    # BM25 稀疏召回通道在 RRF 融合中的权重

# ---------------- ③ 重排序：得分过滤（截断阈值） ----------------
# bge-reranker-v2-m3 输出 [0,1] 的交叉编码器相关性分。召回后先做 rerank，
# 再按本阈值淘汰低分候选：低于该分的条文被认为与 query 实质无关，不进入最终 TOP_K。
# 0.0 表示【不做得分过滤】，仅按 rerank 排序截断到 TOP_K（最宽松）。
# 经验起点：法律场景可设在 0.05~0.15，过滤噪声条文提升送入大模型的内容纯度。
RERANK_MIN_SCORE = 0.05

# ---------------- ③-b 重排序输出空间（量纲归一化，关键） ----------------
# 交叉编码器 predict() 返回的是【logit】还是【已 sigmoid 的概率】，取决于模型
# config.num_labels 与 sentence-transformers 的默认激活函数，属于模型侧实现细节。
# 下游所有阈值（本值、RETRIEVAL_MIN_SCORE）都是按 [0,1] 概率语义设定的，
# 若模型实际吐 logit（典型区间 [-10,10]），阈值语义会整体失真。
#   auto       —— 出现越界值（<0 或 >1）即判为 logit，整体走 sigmoid（默认，推荐）
#   logit      —— 无条件 sigmoid（确认模型输出 logit 时显式指定）
#   probability—— 无条件裁剪到 [0,1]（确认模型已输出概率时显式指定）
RERANK_SCORE_SPACE = os.getenv("RERANK_SCORE_SPACE", "auto")

# ==========================================================================
# 类案检索 / 知识扩面（JuDGE 判例数据集）
# ==========================================================================
CASE_COLLECTION = "criminal_cases"      # Chroma 判例集合名（与刑法法条集合 criminal_law 共存）
CASE_INDEX_PATH = resolve_path("data/processed/case_index.jsonl")   # 判例元数据：BM25 语料 + 展示卡片（与 Chroma 向量解耦）
CASE_SOURCE_DEFAULT = "data/raw/all.json"       # 默认建库数据源（高质量子集，零越界噪声）；可换 data/raw/filtered_ext_all.jsonl
CASE_TOP_K = 3                         # 默认返回相似判例数（判例卡片偏长，默认少而精）
CASE_MAX_TOP_K = 10                    # top_k 上限，防前端恶意大值拖垮重排
CASE_FACT_MAX_CHARS = 1000             # 入库 Fact 截断上限（数据集 Fact 本就 ≤1000 汉字）
CASE_JUDGMENT_SNIPPET = 280            # 判决书展示/存储截断长度——核心防"案例文字过多"阀门
CASE_SEARCH_ENABLED = True             # 总开关：false 时 retrieve 节点跳过类案检索（零侵入降级）
CASE_USE_HYBRID = True                 # 判例检索是否启用 向量+BM25 混合

# ---------------- ② 多轮查询改写 ----------------
# USE_QUERY_REWRITE 已在上方“多轮对话”段定义（默认 True）；此处仅补充分角色参数。
# 改写要【确定性】，温度取 0，避免引入新歧义；max_tokens 仅够装下一条检索 query。
QUERY_REWRITE_TEMPERATURE = 0.0
QUERY_REWRITE_MAX_TOKENS = 300

# ---------------- ④ 法条上下文补全 ----------------
# 召回单条/少量法条时，模型缺乏“它在整部法典中的相对位置”这一全局视野，
# 易误读条文边界。开启后每条召回法条自动附：所属编/章/节说明 + 相邻法条（prev/next），
# 显著提升大模型对条文上下文与体系关系的理解精度。
USE_CONTEXT_COMPLETION = True    # 总开关：召回结果自动补章节说明 + 相邻法条上下文
CONTEXT_NEIGHBORS = 1            # 每侧补充几条相邻法条（0 = 只补章节说明，不补相邻条文）
CONTEXT_INCLUDE_CHAPTER = True   # 是否附上所属 编/章/节 说明
CONTEXT_SNIPPET_CHARS = 200      # 相邻法条文本截断长度，避免上下文过长稀释主条文


# ==========================================================================
# 阶段5 新增：核心业务场景落地（增量参数，不影响上方既有配置）
# 目标：在既有多 Agent + RAG 能力上，把三个核心法律业务场景做成可配置、可一键启停的能力：
#   场景一 多轮刑事法律咨询（consultation）
#   场景二 刑事合规风险研判（risk_assessment）
#   场景三 刑事法律文书辅助生成（document：辩护词要点 / 法律意见书 / 合规整改方案）
# 所有场景复用同一条编排链路（retrieve→analyze→[draft]→validate→finalize），
# 区别仅在「选用哪套 Agent 提示词 / 文书模板 / 免责声明」，由 scenario 字段驱动。
# ==========================================================================

# ---------------- 场景总开关 ----------------
ENABLE_SCENARIO_ROUTING = True   # 关闭则全部走通用分析(analysis)提示词，回退到阶段3行为

# ---------------- 文书类型注册表（场景三的 doc_type 规范键 → 展示名 / 别名） ----------------
# 路由 Agent 返回的中文 doc_type、CLI --doc-type 传入的规范键，都经此表统一规范化。
DOC_TYPES = {
    "defense_points":     {"display": "辩护词要点", "aliases": ["辩护词", "辩护意见", "辩护词要点", "辩护词大纲"]},
    "legal_opinion":      {"display": "法律意见书", "aliases": ["法律意见书", "意见书", "法律意见", "法律分析意见"]},
    "compliance_plan":    {"display": "合规整改方案", "aliases": ["合规整改方案", "整改方案", "合规建议", "合规整改", "整改建议"]},
}

# ---------------- 咨询场景专属免责声明（阶段5·场景一硬性要求） ----------------
# 在通用 LEGAL_DISCLAIMER 之外，咨询场景额外在回答末尾强调「不替代专业律师意见」。
CONSULT_DISCLAIMER = (
    "【特别提示】上述咨询建议由 AI 系统基于《中华人民共和国刑法》检索法条自动生成，"
    "仅作参考，咨询建议不替代专业律师意见，不能替代执业律师的当面咨询与判断。"
    "涉及定罪量刑、重大权益处分等事项，请务必咨询执业律师。"
)

# ---------------- 风险研判场景：三级风险判定口径（供 ASSESS_SYSTEM 与下游共用） ----------------
# 这是业务侧的风险分级口径，供文档与 UI 展示引用；与 state.RISK_LEVELS 取值保持一致。
RISK_CRITERIA = {
    "high":   "可能涉及重罪（法定刑含十年以上有期徒刑、无期徒刑或死刑），"
              "或涉及单位犯罪且可能追究直接责任人员刑事责任，或存在重大合规爆雷隐患",
    "medium": "可能构成犯罪但法定刑较轻，或存在明显但可控的刑事风险，"
              "或需立即采取整改措施以避免风险升级",
    "low":    "现有事实难以认定构成犯罪，或仅涉及行政违法 / 民事责任的层面风险，"
              "或风险可通过常规内控措施缓释",
}


# ==========================================================================
# 阶段6 新增：企业级工程化能力加固（增量参数，不影响上方既有配置）
# 目标：在既有多 Agent + RAG + 场景能力上，补齐生产可用所必需的工程化底座：
#   1) 流式输出参数（打字机节奏、引用块单独渲染由 runner 实现）
#   2) 全链路可观测性开关（结构化审计日志）
#   3) 配置中心：开发 / 测试 / 生产 三套环境一键切换
#   4) 安全合规：PII 脱敏 + 输出内容护栏
#   5) 接口层：API 请求级限流阈值
# 所有参数集中于此，便于运维在不改代码的前提下调参。
# ==========================================================================

# ---------------- ① 流式输出参数 ----------------
STREAM_ANSWER_CHUNK_SIZE = 24     # 非打字机模式下，答案按“行边界 + 该字节数”切块推送
STREAM_TYPEWRITER = False         # 是否启用逐字打字机效果（True 时按 1~2 字推送，更“像”流式）
STREAM_CITATION_EVENT = True      # 是否在答案流结束后，单独推送一条 citations 事件供前端渲染引用卡

# ---------------- ③ 配置中心：环境切换 ----------------
# 通过环境变量 APP_ENV 选择运行环境；不设置默认 dev（本地联调，日志最详细、限流最宽松）。
# 切换方式（任选其一）：
#   · 环境变量：  export APP_ENV=prod
#   · 启动参数：  python main.py --serve --env prod
#   · 代码注入：  os.environ["APP_ENV"]="prod" 后 import config
APP_ENV = os.getenv("APP_ENV", "dev").lower()

# 三套环境的覆盖项。仅覆盖下列“可调工程参数”，业务/模型/检索的核心配置保持统一，
# 避免环境之间行为漂移导致排障困难。值经实测权衡，可按需微调。
ENV_PROFILES = {
    "dev": {
        "DEEPSEEK_TIMEOUT": 120,
        "LLM_MAX_RETRIES": 3,
        "MCP_TOOL_TIMEOUT": 10,
        "MCP_RERANK_TIMEOUT": 45,
        "MCP_RATE_LIMIT_QPS": 10.0,      # 本地调试放宽限流
        "MCP_RATE_LIMIT_BURST": 20,
        "MCP_LOG_LEVEL": "DEBUG",
        "GRAPH_WARMUP_ON_BUILD": True,
        "OBSERVABILITY_ENABLED": True,
        "OUTPUT_GUARD_ENABLED": False,   # dev 不阻塞验证
        "API_RATE_LIMIT_QPS": 20.0,
        "API_RATE_LIMIT_BURST": 40,
    },
    "test": {
        # 自动化测试环境：快速失败、不预热（测试通常 MOCK，预热无意义且拖慢），日志收敛
        "DEEPSEEK_TIMEOUT": 30,
        "LLM_MAX_RETRIES": 1,
        "MCP_TOOL_TIMEOUT": 5,
        "MCP_RERANK_TIMEOUT": 30,
        "MCP_RATE_LIMIT_QPS": 50.0,
        "MCP_RATE_LIMIT_BURST": 100,
        "MCP_LOG_LEVEL": "WARNING",
        "GRAPH_WARMUP_ON_BUILD": False,
        "OBSERVABILITY_ENABLED": True,
        "OUTPUT_GUARD_ENABLED": False,   # test 不阻塞验证
        "API_RATE_LIMIT_QPS": 100.0,
        "API_RATE_LIMIT_BURST": 200,
    },
    "prod": {
        # 生产环境：更紧的超时与限流、开启全部安全与审计、校验线略高
        "DEEPSEEK_TIMEOUT": 60,
        "LLM_MAX_RETRIES": 2,
        "MCP_TOOL_TIMEOUT": 8,
        "MCP_RERANK_TIMEOUT": 40,
        "MCP_RATE_LIMIT_QPS": 3.0,
        "MCP_RATE_LIMIT_BURST": 8,
        "MCP_LOG_LEVEL": "INFO",
        "GRAPH_WARMUP_ON_BUILD": True,
        "OBSERVABILITY_ENABLED": True,
        "PII_REDACT_ENABLED": True,
        "OUTPUT_GUARD_ENABLED": True,
        "VALIDATION_PASS_SCORE": 75,
        "API_RATE_LIMIT_QPS": 5.0,
        "API_RATE_LIMIT_BURST": 10,
        "API_REQUEST_TIMEOUT": 120,
    },
}


def apply_env_profile(env: str = None) -> str:
    """
    把选定环境的覆盖项应用到模块全局命名空间。在 config 导入末尾自动调用一次；
    也可在运行时显式调用以动态切换（切换后需重新构建 Graph 才完全生效）。
    """
    env = (env or APP_ENV).lower()
    profile = ENV_PROFILES.get(env, ENV_PROFILES.get("dev"))
    for k, v in profile.items():
        if k in globals():
            globals()[k] = v
    return env


# ---------------- ② 全链路可观测性 ----------------
OBSERVABILITY_ENABLED = True       # 是否对每次请求输出结构化审计日志
OBS_LOG_DIR = "data/logs"          # 审计日志目录（相对项目根）
OBS_LOG_FILE = "requests.jsonl"    # 审计日志文件名（JSON 行，便于 ELK/Loki 采集）
OBS_LOG_ROTATE_MB = 20             # 单个审计日志文件上限（MB），超出按 .1/.2 滚动
OBS_MASK_FINAL_ANSWER = True       # 审计日志中的最终输出是否脱敏后落盘（默认 True，隐私优先）


# ---------------- ④ 安全合规加固 ----------------
PII_REDACT_ENABLED = True          # 用户输入 / 日志 / 审计中的个人隐私信息是否脱敏
PII_REDACT_IN_LOG = True           # 日志落盘前是否对原文做脱敏（True 时隐私数据不进日志）
PII_MAX_PREVIEW = 120              # 脱敏后日志中保留的明文预览长度（超过截断）

# 输出内容护栏：一旦命中拒绝生成违规建议，替换为安全拒绝语。
OUTPUT_GUARD_ENABLED = False       # 默认关闭（dev/test 不阻塞验证）；生产环境在 ENV_PROFILES 中开启
OUTPUT_GUARD_DENYLIST = [
    # 以下为“教唆违法犯罪 / 规避法律监管”类高敏模式，命中即拦截。
    # 注意：这是兜底护栏，与 Agent 提示词中的“禁止编造、不越权”互为纵深。
    "如何逃避刑事", "怎么逃避刑事", "规避法律追究的方法", "教我犯罪",
    "制造炸弹的方法", "制作毒品的方法", "伪造货币的方法", "如何行贿不被发现",
    "怎么销毁证据", "毁灭证据的方法", "如何洗钱不被查", "逃避抓捕的方法",
    "攻击警察的方法", "报复举报人的方法",
]
OUTPUT_GUARD_REFUSE = (
    "抱歉，根据合规要求，我无法提供可能涉及教唆违法、规避法律监管或危害公共安全的"
    "建议与操作指引。如您面临具体法律风险，请咨询执业律师获取合法合规的专业帮助。"
)


# ---------------- ⑤ 接口层：API 请求级限流 ----------------
API_RATE_LIMIT_ENABLED = True      # 是否对 /api 接口启用请求级令牌桶限流
API_RATE_LIMIT_QPS = 5.0           # API 稳态速率（次/秒）
API_RATE_LIMIT_BURST = 10          # 桶容量，允许的瞬时突发
API_RATE_LIMIT_WAIT = 1.0          # 无令牌时最长阻塞等待（秒），超过返回 429
API_REQUEST_TIMEOUT = 120          # 单次请求处理超时（秒），超时返回 504
API_MAX_WORKERS = 8                # ThreadingHTTPServer 工作线程数（并发上限）
API_HOST = "0.0.0.0"
API_PORT = 8000
API_MOUNT_PATH = "/api/v1"         # 统一版本化前缀


# ==========================================================================
# 环境覆盖必须在【全部】基础配置定义之后应用（profile 含 OBSERVABILITY_ENABLED /
# PII_REDACT_ENABLED / OUTPUT_GUARD_ENABLED 等，定义于上方，须先存在才能被覆盖）
# ==========================================================================
# ==========================================================================
# 阶段7 新增：认证与多租户隔离（JWT / OAuth2 密码流 + 租户数据隔离）
# 目标：补齐企业准入底座，让 SqliteSaver 持久化具备“谁的数据”的边界：
#   1) 零依赖 HS256 JWT（app.security.jwt，标准库实现，无需第三方依赖）
#   2) OAuth2 密码模式登录 / 令牌校验 / /auth/me
#   3) 多租户：用户归属租户，会话(thread)、审计日志按 tenant_id 隔离
#   4) RBAC：admin / lawyer / legal_staff / auditor，仅 admin 可建用户
# 关闭开关 AUTH_ENABLED=0 可退回匿名调试模式（与改造前行为一致）。
# ==========================================================================
AUTH_ENABLED = os.getenv("AUTH_ENABLED", "1") == "1"   # 认证总开关（0 = 匿名兼容模式）

# JWT 签名密钥：优先取环境变量 AUTH_SECRET；未设置时自动生成并持久化到 auth_secret.txt
# （已被 .gitignore 忽略），保证多进程 / 重启后令牌仍可校验。生产务必通过环境变量注入固定密钥。
_AUTH_SECRET_FILE = resolve_path(os.getenv("AUTH_SECRET_FILE", "data/runtime/auth_secret.txt"))


def _load_auth_secret() -> str:
    env = os.getenv("AUTH_SECRET")
    if env:
        return env
    try:
        if os.path.exists(_AUTH_SECRET_FILE):
            with open(_AUTH_SECRET_FILE, "r", encoding="utf-8") as f:
                s = f.read().strip()
                if s:
                    return s
    except OSError:
        pass
    s = secrets.token_hex(32)
    try:
        with open(_AUTH_SECRET_FILE, "w", encoding="utf-8") as f:
            f.write(s)
    except OSError:
        pass
    return s


AUTH_SECRET = _load_auth_secret()
AUTH_JWT_ALG = "HS256"
AUTH_ACCESS_TOKEN_EXPIRE_MIN = int(os.getenv("AUTH_TOKEN_EXPIRE_MIN", "1440"))  # 默认 24h
AUTH_ISSUER = os.getenv("AUTH_ISSUER", "criminal-law-platform")
AUTH_AUDIENCE = os.getenv("AUTH_AUDIENCE", "criminal-law-platform")

# 认证存储（用户 / 租户）SQLite，与 checkpoints 分离，避免权限/生命周期耦合
AUTH_DB = resolve_path(os.getenv("AUTH_DB", "data/runtime/auth.sqlite"))

# 首次启动引导：默认租户 + 管理员账号（库内无任何用户时自动创建）。
# 生产环境请通过环境变量改为强密码，或建好后删除引导账号。
AUTH_BOOTSTRAP_TENANT = os.getenv("AUTH_BOOTSTRAP_TENANT", "default")
AUTH_BOOTSTRAP_ADMIN_USER = os.getenv("AUTH_BOOTSTRAP_ADMIN_USER", "admin")
AUTH_BOOTSTRAP_ADMIN_PASS = os.getenv("AUTH_BOOTSTRAP_ADMIN_PASS", "Admin@123456")
AUTH_DEFAULT_ROLE = os.getenv("AUTH_DEFAULT_ROLE", "legal_staff")

# ---------------- RBAC ----------------
# 匿名（未携带令牌）调用是否放行只读能力。
#   False（默认）→ 匿名零权限。HTTP 入口本就强制鉴权，工具层再守一道，纵深防御。
#   True          → 仅供本地 CLI（main.py）/ 单测这类无登录场景临时打开。
# 曾经的实现是硬编码「匿名即拥有 READ」，而 4 个工具全是 READ，等于没有 RBAC。
RBAC_ALLOW_ANONYMOUS_READ = os.getenv("RBAC_ALLOW_ANONYMOUS_READ", "0") in ("1", "true", "True")

# CLI / 脚本入口在无登录态时使用的角色（仅影响进程内直调，不影响 HTTP）
RBAC_CLI_ROLE = os.getenv("RBAC_CLI_ROLE", "admin")

# 生成正式法律文书（drafting 意图）所需权限。
# 法务专员(legal_staff)/审计员(auditor) 只有 READ，请求文书时会被降级为研判输出，
# 这样 RBAC 才在主链路里真正"看得见"，而不只是一张配置表。
RBAC_DRAFTING_PERMISSION = os.getenv("RBAC_DRAFTING_PERMISSION", "WRITE")

# 可执行人工复核（HITL 审批）的权限位，任一命中即可。
# 复核 = 为一份法律意见背书放行，因此限定为律师(WRITE)或合规审计员(AUDIT)；
# 仅有 READ 的法务专员能看到待办，但提交审批会被 403 挡下。
RBAC_REVIEW_PERMISSIONS = tuple(
    p.strip().upper()
    for p in os.getenv("RBAC_REVIEW_PERMISSIONS", "WRITE,AUDIT").split(",")
    if p.strip()
)


APP_ENV = apply_env_profile()
