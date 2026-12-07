import asyncio


async def get_log_impl(
    service,
    session_name: str,
    lines: int | None = None,
    event_type: str | None = None,
) -> list:
    """Get session history logs."""

    def _log():
        from services.colab.cli_state import history_logger

        events = history_logger().get_history(session_name)
        if event_type:
            events = [e for e in events if e.get("event_type") == event_type]
        if lines:
            events = events[-lines:]
        return events

    return await asyncio.to_thread(_log)


async def list_log_sessions_impl(service) -> list:
    """List session names that have history logs."""

    def _list():
        from services.colab.cli_state import history_logger

        return history_logger().list_sessions()

    return await asyncio.to_thread(_list)


async def export_log_impl(service, session_name: str, output_path: str) -> bool:
    """Export session history to a file."""

    def _export():
        from colab_cli.converter import export_history

        from services.colab.cli_state import history_logger

        events = history_logger().get_history(session_name)
        if not events:
            return False
        export_history(events, session_name, output_path)
        return True

    return await asyncio.to_thread(_export)
