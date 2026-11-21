"""MCP 网关异常族（unify-gateway：网关通道与既有门面共用）。"""


class McpGatewayError(Exception):
    """MCP 网关基础异常。"""


class McpToolNotFoundError(McpGatewayError):
    """工具不存在（本地未注册或网关 RBAC 未授权）。"""


class McpValidationError(McpGatewayError):
    """工具参数校验失败（本地 schema 或网关侧 JSON-RPC -32602）。"""


class McpNoInstanceError(McpGatewayError):
    """无可用 MCP 实例（历史语义保留：网关模式下用于上游全部不可用场景）。"""


class McpCallError(McpGatewayError):
    """调用失败（网络/上游 5xx/限流/熔断/裁决服务不可用）。"""


class McpAuthError(McpGatewayError):
    """网关鉴权失败（agent-token 缺失/无效/过期）。"""


class McpScopeDeniedError(McpGatewayError):
    """数据权限拒绝（网关 AUTHZ_SCOPE_MISS / AUTHZ_L2_DENIED）——用户无权访问目标资源。"""
