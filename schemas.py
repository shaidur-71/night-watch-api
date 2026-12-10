"""
Pydantic schemas and raw validation helpers for Night Watch fraud rule engine.
"""

from typing import List, Optional, Any, Dict, Union
from enum import Enum
from pydantic import BaseModel, Field

class RailEnum(str, Enum):
    NPSB = "NPSB"
    BEFTN = "BEFTN"
    RTGS = "RTGS"
    INTERNAL = "INTERNAL"

class EntryModeEnum(str, Enum):
    ONLINE = "ONLINE"
    POS = "POS"

class SegmentEnum(str, Enum):
    STUDENT = "STUDENT"
    SALARIED = "SALARIED"
    BUSINESS = "BUSINESS"
    ELDERLY = "ELDERLY"
    EXPAT_FAMILY = "EXPAT_FAMILY"
    GENERAL = "GENERAL"

class AgeBandEnum(str, Enum):
    AGE_18_25 = "18-25"
    AGE_26_35 = "26-35"
    AGE_36_45 = "36-45"
    AGE_46_59 = "46-59"
    AGE_60_PLUS = "60+"

class VerdictEnum(str, Enum):
    FRAUD = "FRAUD"
    LEGIT = "LEGIT"

VALID_TYPES = {
    "SESSION_START", "SESSION_END", "RULES_UPDATE", "LOGIN", "DEVICE_CHANGE",
    "SIM_SWAP", "PASSWORD_RESET", "BENEFICIARY_ADD", "TRANSFER", "MFS_CASHOUT",
    "CARD_TXN", "BILL_PAY", "SALARY_CREDIT", "REMITTANCE_IN", "ANALYST_VERDICT"
}
