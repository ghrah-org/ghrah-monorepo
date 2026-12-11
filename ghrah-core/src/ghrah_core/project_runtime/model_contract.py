"""通用的受管模型 Scheme 名称与传输预算。"""

SCHEME = "project-agent-model"
CONTRACT = "ghrah.project-agent-model/v1"
ACTION = "step"
INPUT_ACTION = "project_model_input"
CORE_AGENT_PATH = "/scheme/agent/project"
MAX_INPUT_BYTES = 56 * 1024
DEFAULT_STEP_TIMEOUT_SECONDS = 65
RESULT_LEASE_SECONDS = 65
