"""分层重构期间的旧 Core 域实现。

这里保留从旧 ``ghrah`` 包迁入的 Agent、Ability、Communication 和持久化代码，
供新分层逐步绞杀迁移；新代码不得绕过端口直接依赖本包。
"""
