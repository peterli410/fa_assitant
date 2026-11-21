import argparse
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from mcp.server.mcpserver import Context, MCPServer

from reminder_service import ReminderService, ReminderSpec


def create_server(data_dir: Path, timezone: str | None = None) -> MCPServer:
    @asynccontextmanager
    async def lifespan(server: MCPServer):
        service = ReminderService(data_dir, timezone)
        try:
            service.start()
            yield {"service": service}
        finally:
            service.close()

    server = MCPServer(
        "ReminderAgent",
        instructions=(
            "Manage personal reminders using structured tools. Ask the user for missing schedule "
            "details and confirm destructive changes. Call get_reminder_context before resolving "
            "relative dates. Times without an offset use the service timezone. Poll "
            "get_pending_reminders independently of user turns, speak each notification to the user, "
            "then call acknowledge_reminder with its notification_id. Polling does not consume alerts."
        ),
        lifespan=lifespan,
    )

    def service_for(ctx: Context) -> ReminderService:
        return ctx.request_context.lifespan_context["service"]

    @server.tool()
    def get_reminder_context(ctx: Context) -> dict[str, Any]:
        """Get current ISO time and timezone for interpreting dates such as tomorrow or in ten minutes."""
        service = service_for(ctx)
        return {"now": service.now().isoformat(), "timezone": str(service.timezone)}

    @server.tool()
    def create_reminder(reminder: ReminderSpec, ctx: Context) -> dict[str, Any]:
        """Create a future one-shot or daily/weekly/monthly/yearly reminder.

        Use reminder_type='one-shot' with date_time in ISO 8601 (legacy YYYY-MM-DD HH:MM
        also accepted). Use reminder_type='recurring', recurring_type and time='HH:MM'.
        Weekly requires day_of_week (Monday or mon); monthly requires day_of_month;
        yearly requires month and day. Omit unrelated schedule fields. Dates absent
        from a month are skipped; February 29 fires only in leap years.
        """
        return service_for(ctx).save_reminder(reminder)

    @server.tool()
    def update_reminder(reminder_id: str, reminder: ReminderSpec, ctx: Context) -> dict[str, Any]:
        """Replace the full content and schedule of an existing reminder, preserving its ID.

        First list reminders to identify the target. Provide the complete replacement
        specification, not a partial patch. Already pending occurrences remain unchanged.
        """
        return service_for(ctx).save_reminder(reminder, reminder_id)

    @server.tool()
    def list_reminders(ctx: Context) -> dict[str, Any]:
        """List scheduled reminders with stable IDs and next_run_at; fired one-shots are in pending."""
        return {"items": service_for(ctx).list_reminders()}

    @server.tool()
    def delete_reminder(reminder_id: str, ctx: Context) -> dict[str, Any]:
        """Cancel a reminder by ID and remove all its pending notifications. Confirm intent first."""
        return service_for(ctx).delete_reminder(reminder_id)

    @server.tool()
    def get_pending_reminders(ctx: Context) -> dict[str, Any]:
        """Poll durable due notifications. Reading is non-destructive; speak then acknowledge each ID."""
        return {"items": service_for(ctx).get_pending_reminders()}

    @server.tool()
    def acknowledge_reminder(notification_id: str, ctx: Context) -> dict[str, Any]:
        """Remove one delivered notification, not its recurring schedule. Repeated acknowledgement is safe."""
        return service_for(ctx).acknowledge_reminder(notification_id)

    return server


def main():
    parser = argparse.ArgumentParser(description="Reminder MCP server (no LLM or audio dependencies).")
    parser.add_argument("--transport", choices=["stdio", "streamable-http"], default="stdio")
    parser.add_argument("--data-dir", type=Path, default=Path(__file__).resolve().parent)
    parser.add_argument("--timezone", help="IANA timezone, e.g. Asia/Shanghai; defaults to system timezone")
    parser.add_argument("--port", type=int, default=8001, help="Loopback HTTP port (default: 8001)")
    args = parser.parse_args()
    server = create_server(args.data_dir, args.timezone)
    if args.transport == "stdio":
        server.run()
    else:
        server.run(transport="streamable-http", host="127.0.0.1", port=args.port)


if __name__ == "__main__":
    main()