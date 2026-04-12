import pytest
from cortex.arena import get_arena_manager, WorkItemStatus
from cortex.tools.base import ExecutionContext
from cortex.tools.work_item_tools import CreateWorkItemTool, UpdateWorkItemTool

def test_create_work_item_tool():
    manager = get_arena_manager()
    arena = manager.create_arena(title="Tools Test Arena")
    
    tool = CreateWorkItemTool()
    
    # Missing args
    result = tool.execute({"title": "Fix bug"}, context=ExecutionContext())
    assert not result.success
    assert "Missing arena_id" in result.error
    
    # Success
    result = tool.execute({
        "arena_id": arena.arena_id,
        "title": "Database Schema",
        "description": "Design the tables",
        "depends_on": []
    }, context=ExecutionContext())
    
    assert result.success
    assert "Successfully created WorkItem" in result.output
    
    assert len(arena.work_items) == 1
    item = list(arena.work_items.values())[0]
    assert item.title == "Database Schema"
    assert item.status == WorkItemStatus.READY

def test_update_work_item_tool():
    manager = get_arena_manager()
    arena = manager.create_arena(title="Tools Test Arena 2")
    item = arena.add_work_item(title="Initial Task", work_item_id="TASK-1")
    
    tool = UpdateWorkItemTool()
    
    result = tool.execute({
        "arena_id": arena.arena_id,
        "work_item_id": "TASK-1",
        "status": "completed"
    }, context=ExecutionContext())
    
    assert result.success
    assert "Successfully updated WorkItem" in result.output
    assert item.status == WorkItemStatus.COMPLETED
