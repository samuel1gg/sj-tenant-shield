import uvicorn
import typer
import asyncio
from rich.console import Console
from rich.table import Table
from rich.panel import Panel

app_cli = typer.Typer(name="sj-tenant-shield", help="SJ Tenant Shield – Multi-agent eviction prevention system")
console = Console()


@app_cli.command()
def serve(
    host: str = typer.Option("0.0.0.0", help="Host to bind to"),
    port: int = typer.Option(8080, help="Port to listen on"),
    reload: bool = typer.Option(False, help="Enable auto-reload"),
):
    """Start the FastAPI server."""
    console.print(Panel.fit(
        "[bold green]SJ Tenant Shield[/bold green]\n"
        "[dim]Multi-Agent Eviction Prevention System[/dim]\n"
        f"[yellow]→ Server: http://{host}:{port}[/yellow]",
        border_style="green"
    ))
    uvicorn.run("api.server:app", host=host, port=port, reload=reload)


@app_cli.command()
def simulate(
    phone: str = typer.Option("+14081234567", help="Tenant phone number"),
    message: str = typer.Option(
        "Hi, I'm Maria Lopez at 234 S 7th St San Jose. My landlord gave me a 3-day notice to pay $2,400 rent or quit. I have 2 kids and I've lived here 5 years. Court date is in 8 days. I can't pay it all. Please help.",
        help="Tenant SMS message"
    )
):
    """Simulate an incoming tenant SMS through the full pipeline."""
    async def _run():
        from utils import setup_logging
        setup_logging()
        from agents.orchestrator import Orchestrator
        from db.postgres import init_db

        await init_db()
        orch = Orchestrator()

        console.print(Panel.fit(
            f"[bold]Incoming SMS[/bold]\n[dim]From: {phone}[/dim]\n\n{message}",
            border_style="blue"
        ))

        case = await orch.handle_incoming_sms(phone, message)

        table = Table(title=f"Case Created: {case.case_id}")
        table.add_column("Field", style="cyan")
        table.add_column("Value", style="white")
        table.add_row("Status", case.status.value)
        table.add_row("Urgency", f"[red]{case.urgency.value}[/red]" if case.urgency.value == "critical" else case.urgency.value)
        table.add_row("Eviction Type", case.eviction_type.value)
        table.add_row("Tenant", case.tenant.name)
        table.add_row("Address", case.tenant.address)
        table.add_row("Court Date", str(case.court_date) if case.court_date else "Unknown")
        table.add_row("Legal Findings", str(len(case.legal_findings)))
        table.add_row("Eligible Programs", str(sum(1 for r in case.eligibility_results if r.eligible)))
        table.add_row("Letters Drafted", str(len(case.drafted_letters)))
        table.add_row("Agencies Contacted", str(len(case.agencies_contacted)))
        console.print(table)

    asyncio.run(_run())


@app_cli.command()
def status(case_id: str = typer.Argument(..., help="Case ID to check")):
    """Check the status of a specific case."""
    async def _run():
        from agents.orchestrator import Orchestrator
        orch = Orchestrator()
        data = await orch.get_case_status(case_id)
        if not data:
            console.print(f"[red]Case {case_id} not found[/red]")
            return
        table = Table(title=f"Case Status: {case_id}")
        table.add_column("Field", style="cyan")
        table.add_column("Value")
        for k, v in data.items():
            table.add_row(k, str(v))
        console.print(table)

    asyncio.run(_run())


@app_cli.command()
def worker():
    """Start the Celery worker for background tasks."""
    console.print("[yellow]Starting Celery worker...[/yellow]")
    from workers.celery_app import celery_app
    celery_app.worker_main(["worker", "--loglevel=info", "-Q", "default"])


@app_cli.command()
def beat():
    """Start the Celery beat scheduler for periodic tasks."""
    console.print("[yellow]Starting Celery beat scheduler...[/yellow]")
    from workers.celery_app import celery_app
    celery_app.Beat(loglevel="info").run()


if __name__ == "__main__":
    app_cli()
