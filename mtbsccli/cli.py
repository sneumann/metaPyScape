# coding: utf-8
"""mtbsccli - MetaboScape command-line client.

Usage examples
--------------
  # Configuration
  mtbsccli config set-server http://192.168.1.10/cxf/metaboscape
  mtbsccli config set-key          # prompts securely; never echoes key
  mtbsccli config show

  # Read-only data access
  mtbsccli get projects
  mtbsccli get project <projectId>
  mtbsccli get project-info <projectId>
  mtbsccli get featuretable <featureTableId>
  mtbsccli get feature <featureId>
  mtbsccli get samples <featureTableId>
  mtbsccli get intensity-matrix <featureTableId>
  mtbsccli get spectra <featureId>
  mtbsccli get msms <featureId>
  mtbsccli get eics <featureId>
  mtbsccli get eims <featureId>
  mtbsccli get ccs-models
  mtbsccli get annotation-config <configId>
  mtbsccli get annotation-methods <toolId>

  # mzTab-M conversion
  mtbsccli convert2mztabm <projectId> <featuretableId> -f output.mztab
  mtbsccli -o json convert2mztabm <projectId> <featuretableId> -f output.json
  mtbsccli -o tsv  convert2mztabm <projectId> <featuretableId> -f output.mztab

  # MGF conversion for GNPS
  mtbsccli convert2mgf <projectId> <featuretableId> -f output.mgf

Global flags
-------------
  --server / -s    Override server URL (or set env MTBSC_SERVER)
  --logfile FILE   Append every server request and its status/error to FILE
                   (the API key is never logged; nothing is logged without it)
  --output / -o    Output format: table (default), json, yaml, tsv
                   For convert2mztabm: json writes JSON mzTab-M; tsv/table write TSV.
"""

from __future__ import annotations

import getpass
import importlib.metadata
import os
import sys
import time
from datetime import datetime, timezone
from typing import Optional

import click

import metaPyScape
from metaPyScape.rest import ApiException

from . import config as cfg
from . import output as out
from . import __version__ as _MTBSCCLI_VERSION


def _get_pymztabm_version() -> str:
    """Return the installed mztab_m_io version, or 'unknown' if not found."""
    try:
        return importlib.metadata.version("mztab_m_io")
    except importlib.metadata.PackageNotFoundError:
        pass
    try:
        import mztab_m_io  # noqa: F401
        return getattr(mztab_m_io, "__version__", "unknown")
    except ImportError:
        return "unknown"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


_LOGFILE: Optional[str] = None


def _log(line: str) -> None:
    """Append a timestamped line to the logfile (no-op without --logfile)."""
    global _LOGFILE
    if not _LOGFILE:
        return
    logfile = _LOGFILE
    stamp = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
    try:
        with open(logfile, "a", encoding="utf-8") as fh:
            fh.write(f"{stamp} {line}\n")
    except OSError as exc:
        _LOGFILE = None
        click.echo(
            f"Warning: could not write request log to {logfile}: {exc}", err=True
        )


def _install_request_logging(client: metaPyScape.ApiClient) -> None:
    """Log method, URL, status and error of every request; headers are omitted."""
    rest_client = client.rest_client
    original = rest_client.request

    def logged_request(method, url, query_params=None, *args, **kwargs):
        started = time.monotonic()
        shown = url
        if query_params:
            shown += "?" + "&".join(f"{k}={v}" for k, v in dict(query_params).items()) \
                if isinstance(query_params, dict) else ""
        try:
            resp = original(method, url, query_params, *args, **kwargs)
        except ApiException as exc:
            body = (exc.body or "")
            if isinstance(body, bytes):
                body = body.decode("utf-8", "replace")
            _log(
                f"{method} {shown} -> {exc.status} {exc.reason} "
                f"({time.monotonic() - started:.2f}s) body={body.strip()[:2000]}"
            )
            raise
        except Exception as exc:
            _log(
                f"{method} {shown} -> EXCEPTION {type(exc).__name__}: {exc} "
                f"({time.monotonic() - started:.2f}s)"
            )
            raise
        _log(f"{method} {shown} -> {resp.status} ({time.monotonic() - started:.2f}s)")
        return resp

    rest_client.request = logged_request


def _make_client(server: Optional[str]) -> metaPyScape.ApiClient:
    """Build a configured ApiClient, exiting on missing credentials."""
    url = server or cfg.get_server_url()
    if not url:
        click.echo(
            "Error: No server URL configured.\n"
            "Run:  mtbsccli config set-server <url>\n"
            "  or  export MTBSC_SERVER=<url>",
            err=True,
        )
        sys.exit(1)

    api_key = cfg.get_api_key(prompt_if_missing=True)
    if not api_key:
        click.echo(
            "Error: No API key available.\n"
            f"  export {cfg.API_KEY_ENV}=<key>\n"
            "  or run:  mtbsccli config set-key",
            err=True,
        )
        sys.exit(1)

    configuration = metaPyScape.Configuration()
    configuration.host = url
    client = metaPyScape.ApiClient(
        configuration=configuration,
        header_name="api-key",
        header_value=api_key,
    )
    if _LOGFILE:
        _install_request_logging(client)
    return client


def _handle_api_error(exc: ApiException) -> None:
    click.echo(f"API error {exc.status}: {exc.reason}", err=True)
    if exc.body:
        click.echo(exc.body, err=True)
    sys.exit(1)


def _handle_connection_error(exc: Exception) -> None:
    click.echo(f"Connection error: {exc}", err=True)
    sys.exit(1)


def _call(fn, *args, **kwargs):
    """Call an API method and handle errors uniformly."""
    try:
        return fn(*args, **kwargs)
    except ApiException as exc:
        _handle_api_error(exc)
    except Exception as exc:  # noqa: BLE001
        _handle_connection_error(exc)


# ---------------------------------------------------------------------------
# Root command group
# ---------------------------------------------------------------------------


@click.group(context_settings={"help_option_names": ["-h", "--help"]})
@click.option(
    "--server",
    "-s",
    envvar=cfg.SERVER_URL_ENV,
    metavar="URL",
    help="MetaboScape server base URL (overrides config / env MTBSC_SERVER).",
)
@click.option(
    "--output",
    "-o",
    type=click.Choice(["table", "json", "yaml", "tsv"]),
    default="table",
    show_default=True,
    help="Output format. For convert2mztabm: json writes JSON mzTab-M; tsv/table write TSV.",
)
@click.option(
    "--logfile",
    type=click.Path(dir_okay=False, writable=True),
    default=None,
    help="Append all server requests and their status codes to FILE (API key not logged).",
)
@click.version_option(
    _MTBSCCLI_VERSION,
    "-v",
    "--version",
    prog_name="mtbsccli",
    message=f"%(prog)s %(version)s  (pymzTabM {_get_pymztabm_version()})",
)
@click.pass_context
def cli(
    ctx: click.Context, server: Optional[str], output: str, logfile: Optional[str]
) -> None:
    """mtbsccli – read-only command-line client for MetaboScape."""
    global _LOGFILE
    _LOGFILE = logfile
    ctx.ensure_object(dict)
    ctx.obj["server"] = server
    ctx.obj["output"] = output


# ---------------------------------------------------------------------------
# config subcommands
# ---------------------------------------------------------------------------


@cli.group("config")
def config_group() -> None:
    """Manage mtbsccli configuration."""


@config_group.command("set-server")
@click.argument("url")
def config_set_server(url: str) -> None:
    """Set the MetaboScape server URL and save it to the config file."""
    conf = cfg.load_config()
    conf["server"] = url
    cfg.save_config(conf)
    click.echo(f"Server URL saved: {url}")


@config_group.command("set-key")
def config_set_key() -> None:
    """Securely store the API key in the config file (owner-read-only, 600)."""
    try:
        key = getpass.getpass("MetaboScape API Key: ")
    except (KeyboardInterrupt, EOFError):
        click.echo("\nAborted.", err=True)
        sys.exit(1)

    if not key:
        click.echo("No key entered – nothing saved.", err=True)
        sys.exit(1)

    conf = cfg.load_config()
    conf["api_key"] = key
    cfg.save_config(conf)
    click.echo(f"API key saved to {cfg.CONFIG_FILE} (permissions 600).")
    click.echo(
        f"Tip: you can also export {cfg.API_KEY_ENV}=<key> to avoid writing to disk."
    )


@config_group.command("show")
def config_show() -> None:
    """Display current configuration (API key is masked)."""
    conf = cfg.load_config()

    masked = dict(conf)
    raw_key = masked.get("api_key", "")
    if raw_key:
        masked["api_key"] = ("*" * max(0, len(raw_key) - 4)) + raw_key[-4:]

    click.echo(f"Config file : {cfg.CONFIG_FILE}")
    click.echo(f"  exists    : {cfg.CONFIG_FILE.exists()}")
    for k, v in masked.items():
        click.echo(f"  {k}: {v}")

    env_key = os.environ.get(cfg.API_KEY_ENV, "")
    if env_key:
        click.echo(
            f"  {cfg.API_KEY_ENV} (env): {'*' * max(0, len(env_key) - 4)}{env_key[-4:]}"
        )
    else:
        click.echo(f"  {cfg.API_KEY_ENV} (env): <not set>")


# ---------------------------------------------------------------------------
# get subcommands
# ---------------------------------------------------------------------------


@cli.group("get")
@click.option(
    "--output",
    "-o",
    type=click.Choice(["table", "json", "yaml", "tsv"]),
    default=None,
    help="Output format (overrides the global -o flag).",
)
@click.pass_context
def get_group(ctx: click.Context, output: Optional[str]) -> None:
    """Retrieve one or many resources from MetaboScape."""
    ctx.ensure_object(dict)
    if output is not None:
        ctx.obj["output"] = output


# -- projects ----------------------------------------------------------------


@get_group.command("projects")
@click.pass_context
def get_projects(ctx: click.Context) -> None:
    """List all projects."""
    client = _make_client(ctx.obj["server"])
    result = _call(metaPyScape.ProjectsApi(client).list_all_projects)
    out.format_output(result, ctx.obj["output"])


@get_group.command("project")
@click.argument("project_id")
@click.pass_context
def get_project(ctx: click.Context, project_id: str) -> None:
    """Get a project by PROJECT_ID."""
    client = _make_client(ctx.obj["server"])
    result = _call(metaPyScape.ProjectsApi(client).retrieve_project, project_id)
    out.format_output(result, ctx.obj["output"])


@get_group.command("project-info")
@click.argument("project_id")
@click.pass_context
def get_project_info(ctx: click.Context, project_id: str) -> None:
    """Get detailed task/workflow info for a project by PROJECT_ID."""
    client = _make_client(ctx.obj["server"])
    result = _call(metaPyScape.ProjectsApi(client).retrieve_project_info, project_id)
    out.format_output(result, ctx.obj["output"])


# -- feature tables ----------------------------------------------------------


@get_group.command("featuretable")
@click.argument("featuretable_id")
@click.pass_context
def get_featuretable(ctx: click.Context, featuretable_id: str) -> None:
    """Get a feature table by FEATURETABLE_ID."""
    client = _make_client(ctx.obj["server"])
    result = _call(
        metaPyScape.FeaturetableApi(client).retrieve_feature_table, featuretable_id
    )
    out.format_output(result, ctx.obj["output"])


# -- features ----------------------------------------------------------------


@get_group.command("feature")
@click.argument("feature_id")
@click.pass_context
def get_feature(ctx: click.Context, feature_id: str) -> None:
    """Get a single feature by FEATURE_ID."""
    client = _make_client(ctx.obj["server"])
    result = _call(metaPyScape.FeaturetableApi(client).retrieve_feature, feature_id)
    out.format_output(result, ctx.obj["output"])


@get_group.command("spectra")
@click.argument("feature_id")
@click.pass_context
def get_spectra(ctx: click.Context, feature_id: str) -> None:
    """Get MS ion spectra for a feature by FEATURE_ID."""
    client = _make_client(ctx.obj["server"])
    result = _call(
        metaPyScape.FeaturetableApi(client).retrieve_feature_ion_ms_spectra, feature_id
    )
    out.format_output(result, ctx.obj["output"])


@get_group.command("msms")
@click.argument("feature_id")
@click.pass_context
def get_msms(ctx: click.Context, feature_id: str) -> None:
    """Get MS/MS spectra for a feature by FEATURE_ID."""
    client = _make_client(ctx.obj["server"])
    result = _call(
        metaPyScape.FeaturetableApi(client).retrieve_feature_ms_ms_spectra, feature_id
    )
    out.format_output(result, ctx.obj["output"])


@get_group.command("msms-deiso")
@click.argument("feature_id")
@click.pass_context
def get_msms_deiso(ctx: click.Context, feature_id: str) -> None:
    """Get deisotoped MS/MS spectra for a feature by FEATURE_ID."""
    client = _make_client(ctx.obj["server"])
    result = _call(
        metaPyScape.FeaturetableApi(client).retrieve_feature_ms_ms_spectra_deiso,
        feature_id,
    )
    out.format_output(result, ctx.obj["output"])


@get_group.command("spectra-details")
@click.argument("feature_id")
@click.pass_context
def get_spectra_details(ctx: click.Context, feature_id: str) -> None:
    """Get detailed MS spectrum information for a feature by FEATURE_ID."""
    client = _make_client(ctx.obj["server"])
    result = _call(
        metaPyScape.FeaturetableApi(client).retrieve_feature_ms_spectra_details,
        feature_id,
    )
    out.format_output(result, ctx.obj["output"])


@get_group.command("eics")
@click.argument("feature_id")
@click.pass_context
def get_eics(ctx: click.Context, feature_id: str) -> None:
    """Get Extracted Ion Chromatograms (EICs) for a feature by FEATURE_ID."""
    client = _make_client(ctx.obj["server"])
    result = _call(
        metaPyScape.FeaturetableApi(client).retrieve_eics_for_feature, feature_id
    )
    out.format_output(result, ctx.obj["output"])


@get_group.command("eims")
@click.argument("feature_id")
@click.pass_context
def get_eims(ctx: click.Context, feature_id: str) -> None:
    """Get Extracted Ion Mobilograms (EIMs) for a feature by FEATURE_ID."""
    client = _make_client(ctx.obj["server"])
    result = _call(
        metaPyScape.FeaturetableApi(client).retrieve_eims_for_feature, feature_id
    )
    out.format_output(result, ctx.obj["output"])


# -- samples -----------------------------------------------------------------


@get_group.command("samples")
@click.argument("featuretable_id")
@click.pass_context
def get_samples(ctx: click.Context, featuretable_id: str) -> None:
    """List all samples for a feature table by FEATURETABLE_ID."""
    client = _make_client(ctx.obj["server"])
    result = _call(metaPyScape.SamplesApi(client).list_all_samples, featuretable_id)
    out.format_output(result, ctx.obj["output"])


# -- intensity matrix --------------------------------------------------------


@get_group.command("intensity-matrix")
@click.argument("featuretable_id")
@click.pass_context
def get_intensity_matrix(ctx: click.Context, featuretable_id: str) -> None:
    """Get the intensity matrix for a feature table by FEATURETABLE_ID."""
    client = _make_client(ctx.obj["server"])
    result = _call(
        metaPyScape.FeaturetableApi(client).retrieve_intensity_matrix, featuretable_id
    )
    out.format_output(result, ctx.obj["output"])


# -- CCS prediction ----------------------------------------------------------


@get_group.command("ccs-models")
@click.pass_context
def get_ccs_models(ctx: click.Context) -> None:
    """List available CCS prediction models."""
    client = _make_client(ctx.obj["server"])
    result = _call(metaPyScape.CcspredictApi(client).list_ccs_predict_models)
    out.format_output(result, ctx.obj["output"])


# -- annotations -------------------------------------------------------------


@get_group.command("annotation-config")
@click.argument("config_id")
@click.pass_context
def get_annotation_config(ctx: click.Context, config_id: str) -> None:
    """Get an annotation configuration by CONFIG_ID."""
    client = _make_client(ctx.obj["server"])
    result = _call(
        metaPyScape.FeaturetableApi(client).retrieve_annotation_configuration_by_id,
        config_id,
    )
    out.format_output(result, ctx.obj["output"])


@get_group.command("annotation-methods")
@click.argument("tool_id")
@click.pass_context
def get_annotation_methods(ctx: click.Context, tool_id: str) -> None:
    """List annotation methods for a given annotation tool by TOOL_ID."""
    client = _make_client(ctx.obj["server"])
    result = _call(
        metaPyScape.FeaturetableApi(client).retrieve_annotation_methods_by_tool_id,
        tool_id,
    )
    out.format_output(result, ctx.obj["output"])


# ---------------------------------------------------------------------------
# convert2mztabm command
# ---------------------------------------------------------------------------


@cli.command("convert2mztabm")
@click.argument("project_id")
@click.argument("featuretable_id")
@click.option(
    "--out-file",
    "-f",
    required=True,
    type=click.Path(dir_okay=False, writable=True),
    help="Path to write the mzTab-M file (.mztab for TSV, .json for JSON).",
)
@click.pass_context
def convert2mztabm(
    ctx: click.Context,
    project_id: str,
    featuretable_id: str,
    out_file: str,
) -> None:
    """Convert a MetaboScape feature table to mzTab-M format.

    PROJECT_ID is the UUID of the project and FEATURETABLE_ID is the UUID of
    the feature table to convert.  The output format is controlled by the
    global -o / --output flag: use ``-o json`` for JSON mzTab-M output or
    ``-o tsv`` / ``-o table`` (default) for TSV mzTab-M output.
    """
    import mztab_m_io as mztabm
    from .convert import _METABOSCAPE_VERSION, build_mztabm as _build_mztabm

    fmt = ctx.obj["output"]
    mztabm_format = "json" if fmt == "json" else "tsv"

    client = _make_client(ctx.obj["server"])
    project_api = metaPyScape.ProjectsApi(client)
    featuretable_api = metaPyScape.FeaturetableApi(client)
    samples_api = metaPyScape.SamplesApi(client)

    project = _call(project_api.retrieve_project, project_id)
    try:
        project_info = project_api.retrieve_project_info(project_id)
    except ApiException as exc:
        click.echo(
            f"Error: could not retrieve project info for project {project_id} "
            "(required for the sample attributes / study design of the mzTab-M "
            "file). The server reported the following error:",
            err=True,
        )
        _handle_api_error(exc)
    except Exception as exc:  # noqa: BLE001
        _handle_connection_error(exc)
    feature_table = _call(featuretable_api.retrieve_feature_table, featuretable_id)
    samples = _call(samples_api.list_all_samples, featuretable_id)
    intensity_matrix = _call(
        featuretable_api.retrieve_intensity_matrix, featuretable_id
    )

    # Look up polarity and software version from the project's feature tables.
    polarity = None
    for exp in getattr(project, "experiments", None) or []:
        for ft in getattr(exp, "feature_tables", None) or []:
            if getattr(ft, "id", None) == featuretable_id:
                polarity = getattr(ft, "polarity", None)
                break
        if polarity is not None:
            break

    mztab_obj = _build_mztabm(
        project=project,
        project_info=project_info,
        feature_table=feature_table,
        samples=samples,
        intensity_matrix=intensity_matrix,
        featuretable_id=featuretable_id,
        polarity=polarity,
        software_version=_METABOSCAPE_VERSION,
        converter_version=_MTBSCCLI_VERSION,
    )

    result = mztabm.write(mztab_obj, out_file, format=mztabm_format)
    if not result.success:
        for msg in (result.messages or []):
            click.echo(f"Warning: {msg}", err=True)
    click.echo(f"Wrote mzTab-M ({mztabm_format}) to {out_file}", err=True)


# ---------------------------------------------------------------------------
# convert2mgf command
# ---------------------------------------------------------------------------


@cli.command("convert2mgf")
@click.argument("project_id")
@click.argument("featuretable_id")
@click.option(
    "--out-file",
    "-f",
    required=True,
    type=click.Path(dir_okay=False, writable=True),
    help="Path to write the MGF file.",
)
@click.pass_context
def convert2mgf(
    ctx: click.Context,
    project_id: str,
    featuretable_id: str,
    out_file: str,
) -> None:
    """Convert MS/MS spectra to MGF format for GNPS submission.

    PROJECT_ID is the UUID of the project and FEATURETABLE_ID is the UUID of
    the feature table.  Scan polarity is read from the feature table metadata
    and written as the ``IONMODE`` field in each spectrum block.  Only features
    that have at least one MS/MS spectrum with peaks are written to the output
    file; features without MS/MS data are silently skipped.
    """
    from .convert import build_mgf as _build_mgf

    client = _make_client(ctx.obj["server"])
    project_api = metaPyScape.ProjectsApi(client)
    featuretable_api = metaPyScape.FeaturetableApi(client)

    project = _call(project_api.retrieve_project, project_id)
    feature_table = _call(featuretable_api.retrieve_feature_table, featuretable_id)

    # Look up polarity from the project's feature table metadata.
    polarity = None
    for exp in getattr(project, "experiments", None) or []:
        for ft in getattr(exp, "feature_tables", None) or []:
            if getattr(ft, "id", None) == featuretable_id:
                polarity = getattr(ft, "polarity", None)
                break
        if polarity is not None:
            break

    msms_map: dict = {}
    ms1_map: dict = {}
    n_features = len(feature_table or [])
    for i, feature in enumerate(feature_table or [], start=1):
        if feature.id:
            msms_info_list = _call(
                featuretable_api.retrieve_feature_ms_ms_spectra, feature.id
            )
            msms_map[feature.id] = msms_info_list or []
            ms1_info_list = _call(
                featuretable_api.retrieve_feature_ion_ms_spectra, feature.id
            )
            ms1_map[feature.id] = ms1_info_list or []
        if i % 100 == 0 or i == n_features:
            click.echo(f"  fetched spectra for {i}/{n_features} features …", err=True)

    content = _build_mgf(feature_table, msms_map, ms1_map, polarity=polarity)

    with open(out_file, "w", encoding="utf-8") as fh:
        fh.write(content)

    n_written = content.count("BEGIN IONS")
    click.echo(
        f"Wrote MGF with {n_written} spectrum block(s) to {out_file}", err=True
    )


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def main() -> None:
    cli()


if __name__ == "__main__":
    main()
