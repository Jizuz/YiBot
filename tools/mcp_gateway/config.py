"""MCP 网关配置：统一网关通道（DubheHub）环境变量集中管理（unify-gateway）。

Nacos 订阅 / 实例 LB / 熔断 / 换实例重试已下沉网关（APISIX discovery + 插件链），
本配置只保留：网关通道连接、工具发现与既有工具名常量。
"""
import os

from dotenv import load_dotenv

load_dotenv()

# ==================== DubheHub 统一网关通道 ====================
# 网关数据面入口（APISIX）
GATEWAY_BASE = os.getenv("DUBHEHUB_GATEWAY_BASE", "http://127.0.0.1:19080").strip()
# 服务身份令牌（控制面 /internal/agent/token 签发）
DUBHEHUB_AGENT_TOKEN = os.getenv("DUBHEHUB_AGENT_TOKEN", "").strip()
# 控制面地址（能力集市 capability/list 拉取授权工具）
DUBHEHUB_CONTROL_PLANE_BASE = (
    os.getenv("DUBHEHUB_CONTROL_PLANE_BASE", "http://127.0.0.1:18081").strip()
)
# 控制面内网隔离内部令牌（未开启 token 校验时留空）
DUBHEHUB_INTERNAL_TOKEN = os.getenv("DUBHEHUB_INTERNAL_TOKEN", "").strip()
# 网关通道调用超时(秒)
MCP_TIMEOUT = float(os.getenv("MCP_TIMEOUT", "30"))
# 能力集市工具缓存 TTL(秒)
MCP_TOOL_CACHE_TTL = float(os.getenv("MCP_TOOL_CACHE_TTL", "300"))

# ==================== MCP Server 暴露的工具名(按控制面集市注册配置) ====================
TOOL_GET_WEATHER = "queryWeather"            # 查天气,参数: city
TOOL_GET_RIGHT_LIST = "get_right_list"       # 查用户权益,参数: userId(int)
TOOL_GET_NEARBY_STORES = "get_nearby_stores"  # 查附近门店,参数: location
TOOL_SEARCH_KNOWLEDGE_BASE = "search_knowledge_base"  # 健康科普知识库检索

# search_knowledge_base 的工具描述(与 MCP Server 端注册保持一致)
SEARCH_KB_TOOL_DESC = (
    "健康科普知识库检索工具（向量+BM25关键词双路召回，RRF融合排序，支持按健康分组过滤），仅用于健康科普助手场景。"
    "当用户咨询疾病、症状、用药、饮食养生、就医建议等健康科普问题时调用，从知识库检索权威科普片段作为回答依据；"
    "若用户明确限定某类健康分组（如心血管、呼吸、儿童健康等）可通过docGroup过滤。"
    "超出健康科普范围的问题不要调用本工具，也不要编造知识库中没有的医学内容。"
)
