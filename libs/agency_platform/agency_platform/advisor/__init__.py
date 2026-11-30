"""Guided advisor (docs/systems/advisor.md): forms with realistic choices, questions picked from the data,
answers that filter candidates, a transparent shortlist. Pure — the gateway does the I/O."""
from agency_platform.advisor.config import AdvisorFile, DomainConfig, Option, Question, Rule, StepConfig, SwitchConfig
from agency_platform.advisor.engine import Advisor, Choice, Form, FormQuestion, Result, Session, Switch, Trip
from agency_platform.advisor.picker import Pick, pick

__all__ = ["Advisor", "AdvisorFile", "Choice", "DomainConfig", "Form", "FormQuestion", "Option", "Pick", "Question",
           "Result", "Rule", "Session", "StepConfig", "Switch", "SwitchConfig", "Trip", "pick"]
