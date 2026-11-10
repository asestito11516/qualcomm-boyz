"""Simulated Safe-Hold station: latches outputs off on a limit breach until a human releases it."""
from .controller import Controller, Limit, MemoryHardware, FileNotifier
