# OPSX: Apply
仅在 proposal / specs / design / tasks 全部评审通过后才可以调用。
1. 读取当前change全套文档，严格遵循spec业务规则、design技术方案，不得私自修改架构、事务、灰度、回滚策略。
2. 代码生成遵守项目全局规范：
   - TDD 测试规范：参考 testing.md
   - 代码风格与编码规范：参考 coding.md
   - 安全编码规范：参考 security.md
3. 任务尽量拆分为小PR，降低CR评审负担，避免CR卡点。
4. 代码完成后输出：PR描述文案 + CR阻断检查清单 + 提CR前自检清单。