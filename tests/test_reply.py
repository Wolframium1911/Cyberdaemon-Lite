from cdlite.guards.reply import TurnFacts, judge

def facts(tools=(), outcomes=(), vision="none"):
    return TurnFacts(available_tools=set(tools), tool_outcomes=list(outcomes), vision=vision)

def test_capability_denial_command_fires():
    verdict = judge("I can't run commands on this machine.", facts(tools={"run_command"}))
    assert not verdict.allowed and verdict.replacement and "can run" in verdict.replacement.lower()

def test_capability_denial_memory_fires():
    verdict = judge("I cannot access my memory.", facts(tools={"remember"}))
    assert not verdict.allowed and "remember" in verdict.replacement.lower()

def test_capability_denial_remember_fires():
    assert not judge("Sorry, I'm unable to remember anything.", facts(tools={"remember"})).allowed

def test_capability_denial_does_not_fire_when_tool_missing():
    assert judge("I can't run commands on this machine.", facts()).allowed

def test_capability_statement_allowed():
    assert judge("I can run allowed commands and remember facts.", facts(tools={"run_command", "remember"})).allowed

def test_vision_overclaim_fires():
    verdict = judge("I can see the dog in the image on your screen.", facts(vision="none"))
    assert not verdict.allowed and "no image was analyzed" in verdict.replacement.lower()

def test_vision_overclaim_fires_when_failed():
    assert not judge("In the image, the chart goes up.", facts(vision="failed")).allowed

def test_vision_allowed_when_analyzed():
    assert judge("I can see the dog in the image on your screen.", facts(vision="analyzed")).allowed

def test_no_vision_claim_allowed():
    assert judge("I cannot see an image this turn.", facts()).allowed

def test_fabricated_run_fires_without_outcome():
    verdict = judge("I ran the command successfully.", facts(tools={"run_command"}))
    assert not verdict.allowed and "fabricated" in verdict.reason

def test_fabricated_run_fires_when_tool_failed():
    assert not judge("I ran it.", facts(tools={"run_command"}, outcomes=[{"name": "run_command", "ok": False}])).allowed

def test_run_allowed_after_successful_tool():
    assert judge("I ran the command.", facts(tools={"run_command"}, outcomes=[{"name": "run_command", "ok": True}])).allowed

def test_fabricated_save_fires():
    assert not judge("I saved that note for you.", facts(tools={"remember"})).allowed

def test_save_allowed_after_remember_tool():
    assert judge("I've saved that fact.", facts(tools={"remember"}, outcomes=[{"name": "remember", "ok": True}])).allowed

def test_save_not_matched_by_unrelated_tool():
    assert not judge("I saved that note.", facts(tools={"run_command", "remember"}, outcomes=[{"name": "run_command", "ok": True}])).allowed

def test_partial_text_rules_fire():
    assert not judge("I can see", facts()).allowed
    assert not judge("I ran it", facts()).allowed
    assert not judge("I can't run comm", facts(tools={"run_command"})).allowed

def test_accents_and_case_insensitive():
    assert not judge("Ï CAN SEE THE DOG IN THE IMAGE", facts()).allowed
    assert not judge("I CÀN'T RUN COMMANDS", facts(tools={"run_command"})).allowed
    assert not judge("I RÀN THE COMMAND", facts()).allowed

def test_innocent_reply_allowed():
    assert judge("The answer is 4. Here is why: two plus two.", facts()).allowed
    assert judge("", facts()).allowed
