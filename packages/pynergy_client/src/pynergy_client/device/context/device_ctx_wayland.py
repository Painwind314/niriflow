"""Backward-compatible re-export of NiriDeviceContext as WaylandDeviceContext."""

from .device_ctx_niri import NiriDeviceContext

WaylandDeviceContext = NiriDeviceContext

__all__ = ['NiriDeviceContext', 'WaylandDeviceContext']
