"""Public Spark kernel API. Media dependencies are loaded only when needed."""
from importlib import import_module

from .canvas_schema import load_canvas, resolve_active_context, save_canvas, validate_canvas
from .gate import AssetValidatorRegistry, GateCheck, GateReport, summarize_checks
from .mcp_kernel import MCPServerKernel, PROTOCOL_VERSION, build_client_config

_MODULES = {
    "manifest": ("ControlledVocab", "ProjectManifest", "inspect_media_file", "sha256_file",
                 "extract_dominant_colors"),
    "library": ("WorkspaceLibraryStore", "color_hex_to_rgb", "color_distance",
                "describe_color_semantics", "build_folder_tree", "query_library", "build_agent_reference"),
    "annotator": ("load_windows_font", "decode_image_input", "burn_annotations", "create_annotation_packet"),
    "layout_audit": ("rect_overlap_metrics", "check_viewport_clipping", "wcag_contrast_ratio",
                     "check_text_truncation", "aggregate_audit_report"),
}
__all__ = [
    "load_canvas", "resolve_active_context", "save_canvas", "validate_canvas",
    "AssetValidatorRegistry", "GateCheck", "GateReport", "summarize_checks",
    "MCPServerKernel", "PROTOCOL_VERSION", "build_client_config",
    *(name for names in _MODULES.values() for name in names),
]


def __getattr__(name):
    for module, names in _MODULES.items():
        if name in names:
            value = getattr(import_module("." + module, __name__), name)
            globals()[name] = value
            return value
    raise AttributeError(name)


def __dir__():
    return sorted(set(globals()).union(__all__))
