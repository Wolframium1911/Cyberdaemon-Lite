import pytest
from cdlite.memory import Memory

@pytest.fixture()
def memory(tmp_path):
    mem = Memory(tmp_path / "data" / "test.sqlite3")
    yield mem
    mem.close()

def test_turns_round_trip(memory):
    memory.add_turn("user", "hello"); memory.add_turn("assistant", "hi there")
    assert [(t.role, t.text) for t in memory.recent_turns(10)] == [("user", "hello"), ("assistant", "hi there")]
    assert memory.recent_turns(1)[0].text == "hi there" and memory.recent_turns(0) == []

def test_remember_recall_with_provenance(memory):
    fact_id = memory.remember("Ada prefers tea in the morning", source="user")
    results = memory.recall("tea morning", 5)
    assert results and results[0].id == fact_id
    assert results[0].text == "Ada prefers tea in the morning"
    assert results[0].source == "user" and results[0].ts and results[0].score is not None

def test_recall_ranking_prefers_more_matches(memory):
    memory.remember("python testing with pytest", source="user")
    memory.remember("python programming language", source="model")
    assert memory.recall("python testing pytest", 5)[0].text.startswith("python testing")

def test_stopword_and_punctuation_queries_return_empty(memory):
    memory.remember("the cat sits", source="user")
    assert memory.recall("the and or of", 5) == []
    assert memory.recall('"', 5) == [] and memory.recall("*", 5) == [] and memory.recall("?!...", 5) == []

def test_fts_escaping_does_not_raise(memory):
    memory.remember("python code near the river", source="user")
    assert memory.recall('"python"', 5)
    assert memory.recall("NEAR(", 5) or memory.recall("near", 5)
    memory.recall('"', 5); memory.recall("*", 5); memory.recall('python OR ("', 5)

def test_forget_removes_fact(memory):
    fact_id = memory.remember("temporary umbrella fact", source="user")
    assert memory.recall("umbrella", 5)
    assert memory.forget(fact_id) is True and memory.recall("umbrella", 5) == []
    assert memory.forget(fact_id) is False

def test_recall_no_match(memory):
    memory.remember("Ada likes geology", source="user")
    assert memory.recall("quantum zebra", 5) == []
