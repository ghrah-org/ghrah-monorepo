"""为只保留当前进度的尝试和人类输入记录追加不可变的时间依据。"""


def _model_event(trigger: str, kind: str) -> str:
    return f"""
    CREATE TRIGGER record_{kind} {trigger}
    BEGIN
        INSERT INTO agent_events(agent_id,branch_id,kind,base_node_id,turn_id,delivery_id,
            instance_id,execution_generation,call_id,cause_id)
        SELECT e.agent_id,e.branch_id,'{kind}',e.base_node_id,e.turn_id,e.delivery_id,
            a.instance_id,a.generation,a.call_id,e.event_id
        FROM model_attempts a JOIN model_iterations i USING(request_id)
        JOIN agent_events e ON e.turn_id=i.turn_id AND e.call_id=a.call_id
        WHERE a.call_id=NEW.call_id AND e.kind='model_requested';
        SELECT CASE WHEN changes()!=1 THEN RAISE(ABORT,'missing model request') END;
    END
    """


def _input_event(name: str, trigger: str, cause: str) -> str:
    return f"""
    CREATE TRIGGER record_{name}_input {trigger}
    BEGIN
        INSERT INTO agent_events(agent_id,branch_id,kind,base_node_id,turn_id,delivery_id,
            instance_id,execution_generation,call_id,tool_name,cause_id)
        SELECT d.agent_id,d.branch_id,'input_' || NEW.status,b.head_node_id,t.turn_id,d.delivery_id,
            d.instance_id,d.execution_generation,c.call_id,c.tool_name,e.event_id
        FROM managed_tool_calls c JOIN turns t USING(turn_id) JOIN deliveries d USING(delivery_id)
        JOIN action_chain_branches b USING(branch_id)
        JOIN agent_events e ON e.turn_id=t.turn_id AND {cause}
        WHERE c.turn_id=NEW.turn_id AND c.model_step=NEW.model_step AND c.position=NEW.position;
        SELECT CASE WHEN changes()!=1 THEN RAISE(ABORT,'missing input cause') END;
    END
    """


HISTORY_SCHEMA = (
    "CREATE INDEX agent_event_batch ON agent_events(batch_id,position)",
    "CREATE INDEX agent_branch_position ON agent_events(branch_id,position)",
    _model_event("AFTER INSERT ON model_receipts", "model_received"),
    _model_event(
        "AFTER UPDATE OF status ON model_attempts WHEN NEW.status='dispatched'", "model_dispatched"
    ),
    _model_event(
        "AFTER UPDATE OF status ON model_attempts WHEN NEW.status='interrupted'",
        "model_interrupted",
    ),
    _input_event("open", "AFTER INSERT ON human_input_requests", "e.node_id=c.decision_node_id"),
    _input_event(
        "close",
        "AFTER UPDATE OF status ON human_input_requests WHEN NEW.status!=OLD.status",
        "e.kind='input_pending' AND e.call_id=c.call_id",
    ),
)
