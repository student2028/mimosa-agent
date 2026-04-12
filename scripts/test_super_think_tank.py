import asyncio
import os
import sys

from textwrap import dedent

# Setup path so cortex is available
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from cortex.arena import get_arena_manager, ParticipantKind, ArenaMode, DiscussionStatus
from server import _run_arena_turns

async def main():
    manager = get_arena_manager()
    arena = manager.create_arena(
        title="Super Think Tank - The Python Debugger Crucible",
        mode=ArenaMode.DEVELOP,
        task_goal=dedent("""
            We have a critical script 'buggy.py' that does not work.
            Goal: The Coder must fix 'buggy.py' and prove it works by running it with RunCommandTool in bash.
            If there are errors, handle them.
            The Reviewer must inspect the code. Only Conclude when both agree it's flawless and executed cleanly.
        """).strip()
    )

    # 1. Provide the buggy script
    with open("buggy.py", "w") as f:
        f.write(dedent("""
            def calculate_fibonacci(n)
                if n < 0:
                    print("Invalid")
                elif n == 0:
                    return 0
                elif n == 1:
                    return 1
                else
                    return calculate_fibonacci(n-1) + calculate_fibonacci(n-2)

            print("Fib 5 is:", calculate_fibonacci(5))
        """).strip())

    print(f"Arena created: {arena.arena_id}")

    # 2. Add agents
    coder = arena.add_participant(
        name="Coder",
        kind=ParticipantKind.AGENT,
        role_prompt="You are a strict Python expert. Your job is to fix buggy.py. "
                    "You MUST use the replace_file_content or write_to_file tool to fix it. "
                    "You MUST use run_command ('python buggy.py') to test your code. "
                    "When done, use [handoff: Reviewer] to ask for a code review."
    )

    reviewer = arena.add_participant(
        name="Reviewer",
        kind=ParticipantKind.AGENT,
        role_prompt="You are an extremely picky Code Reviewer. "
                    "You must inspect Coder's fixes to buggy.py using view_file. "
                    "If the code smells or is not tested, critique it and [handoff: Coder]. "
                    "If the code looks perfect and tests passed, you MUST [stance: conclude] and [terminate: resolved]."
    )

    orchestrator = arena.add_participant(
        name="Orchestrator",
        kind=ParticipantKind.AGENT,
        metadata={"moderator": True},
        role_prompt="You are the Chairperson. "
                    "You only intervene when the debate is looping without progress. "
                    "Identify the core disagreement, propose a concrete next step (e.g., 'Coder, run the script and show the output'), "
                    "and hand off to the relevant person."
    )

    print("Participants:", [p.name for p in arena.participants.values()])

    # 3. Simulate the user dropping the problem
    user = arena.add_participant(name="User", kind=ParticipantKind.USER)
    arena.append_message(
        participant=user,
        content="Please fix buggy.py and ensure it prints 'Fib 5 is: 5'."
    )

    # 4. Run loop
    turns_run = 0
    max_turns = 15

    while arena.discussion_status != DiscussionStatus.CONCLUDED and turns_run < max_turns:
        print(f"\\n--- Turn {turns_run + 1} ---")
        messages = await _run_arena_turns(arena, turns=1)
        if not messages:
            print("No messages generated or agents stuck.")
            break
        
        for msg in messages:
            print(f"[{msg['participant_name']}]:\\n{msg['content']}\\n")

        turns_run += 1

    print("\\n=== Arena Summary ===")
    print(arena.task_state.render())
    
    arena.shared_memory.add(
        content="Successfully demonstrated Super Think Tank Coder vs Reviewer sandbox execution on buggy.py",
        tags=["test_case", "think_tank", "verified"],
    )

if __name__ == "__main__":
    asyncio.run(main())
