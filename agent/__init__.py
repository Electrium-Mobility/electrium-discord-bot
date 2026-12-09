"""Onboarding agent: an LLM that answers new members' questions from the Outline docs.

core, llm, outline and limits have no Discord code, so they can be unit-tested on
their own. members.py holds the tools that look at or act on a Discord member.
cogs/agent.py connects everything to Discord.
"""
