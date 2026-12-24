"""AI Lounge remote MCP connector metadata.

OAuth is delegated to a compatible MCP client. OMNIS deliberately does not
collect, persist, refresh, or proxy AI Lounge OAuth credentials in this phase.
"""
from __future__ import annotations


def connector_descriptor() -> dict:
    """Return a non-secret, stable connector descriptor for the tenant console."""
    return {
        "id": "ai-lounge",
        "name": "AI Lounge",
        "description": (
            "AI market intelligence, fundraising, competitor research, "
            "community discovery and builder resources."
        ),
        "endpoint": "https://mcp.lounge.ai/mcp",
        "transport": "streamable-http",
        "authentication": {
            "scheme": "OAuth 2.1",
            "pkce_required": True,
            "dynamic_client_registration": True,
            "user_consent_required": True,
        },
        "availability": "external_mcp_client",
        "omnis_proxy": {
            "enabled": False,
            "reason": (
                "The current OMNIS release does not implement the OAuth callback, "
                "encrypted token vault, refresh lifecycle, or MCP Streamable HTTP proxy."
            ),
        },
        "capabilities": {
            "research": [
                "companies", "deals", "company_news", "news_research",
                "research_reports", "newsletters", "revenue_leaderboard",
                "stocks", "agents", "benchmarks", "model_leaderboard",
                "reviews", "valuation_comps",
            ],
            "fundraising": [
                "investors", "investor_contacts", "member_ventures",
                "warm_paths", "ai_founders", "my_investor_pipeline",
                "press_contacts", "add_to_pipeline", "request_intro",
            ],
            "community_and_builders": [
                "events", "members", "member_profile", "people_to_meet",
                "mastermind_recaps", "community_leaderboard", "city_communities",
                "jobs", "skills", "hot_repos", "prompts", "tutorials",
                "loops", "perks", "launches_and_beta", "member_repos",
            ],
            "account_actions": [
                "rsvp_event", "follow_member", "upvote", "create_post",
                "comment", "post_launch", "request_beta_testers",
                "offer_to_test", "leave_beta_feedback", "write_review",
                "save_job_alert", "save_item", "update_my_profile",
            ],
        },
        "safety": {
            "external_content_is_untrusted": True,
            "explicit_user_request_required_for_mutations": True,
            "show_exact_text_and_obtain_approval_before_publication": True,
            "no_credentials_in_repository_or_browser_storage": True,
        },
        "setup": {
            "instructions_url": "https://ai.lounge.ai/mcp",
            "steps": [
                "Add https://mcp.lounge.ai/mcp as a remote Streamable HTTP MCP server.",
                "Complete the AI Lounge OAuth sign-in and consent screen.",
                "Use the connector from the authenticated MCP client.",
            ],
        },
    }
