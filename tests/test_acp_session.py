import pytest
import time
from cortex.acp.session import AcpSessionStore, SessionCreateRateLimiter

def test_rate_limiter():
    limiter = SessionCreateRateLimiter(max_requests=2)
    limiter.window_s = 0.1 # Bypass constructor min limit of 1.0s
    # consumed 1
    assert limiter.consume() is True
    # consumed 2
    assert limiter.consume() is True
    # consumed 3 (should block)
    assert limiter.consume() is False
    
    # wait for window
    time.sleep(0.15)
    
    # window reset
    assert limiter.consume() is True

def test_session_creation_and_retrieval():
    store = AcpSessionStore(max_sessions=10, idle_ttl_s=10)
    session = store.create_session(cascade_id="casc_123", cwd="/tmp")
    
    assert session.cascade_id == "casc_123"
    assert session.cwd == "/tmp"
    assert session.active_run_id is None
    
    # Retrieve
    retrieved = store.get_session(session.session_id)
    assert retrieved is not None
    assert retrieved.cascade_id == "casc_123"

def test_active_run_tracking():
    store = AcpSessionStore()
    session = store.create_session("casc_test")
    
    store.set_active_run(session.session_id, "run_abc")
    assert session.active_run_id == "run_abc"
    assert store.active_count == 1
    
    store.clear_active_run(session.session_id)
    assert session.active_run_id is None
    assert store.active_count == 0

def test_lru_eviction():
    # Store with max 2 sessions
    store = AcpSessionStore(max_sessions=2, idle_ttl_s=60)
    
    s1 = store.create_session("c1")
    s2 = store.create_session("c2")
    
    # touch s1 to make s2 the "oldest"
    time.sleep(0.01)
    store.get_session(s1.session_id) 
    
    # Create 3rd session, should evict s2
    s3 = store.create_session("c3")
    
    assert store.has_session(s1.session_id) is True
    assert store.has_session(s3.session_id) is True
    assert store.has_session(s2.session_id) is False

def test_ttl_reaping():
    # Bypass TTL min limit of 60s
    store = AcpSessionStore()
    store.idle_ttl_s = 0.1
    
    s1 = store.create_session("c1")
    store.set_active_run(s1.session_id, "run1")
    
    s2 = store.create_session("c2")
    
    # wait for TTL to expire
    time.sleep(0.15)
    
    # Creating a new session triggers reaper
    s3 = store.create_session("c3")
    
    # s1 is kept because it has an active run
    assert store.has_session(s1.session_id) is True
    # s2 is reaped because it was idle
    assert store.has_session(s2.session_id) is False
    assert store.has_session(s3.session_id) is True
