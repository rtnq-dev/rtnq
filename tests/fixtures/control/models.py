"""Synthetic line models. No physical equipment or safety functionality."""
from rtnq import field, model, require

Line = model("Line", code=field("", nonempty=True, unique=True),
             running=False, cycle=field(0, min=0),
             min_mass_mg=field(99000, min=1),
             max_mass_mg=field(101000, min=1)).strict()
Station = model("Station", line_id=field("", references="Line"),
                code=field("", nonempty=True, unique=True),
                position=field(1, min=1, max=3),
                role=field("INFEED", choices=["INFEED", "INSPECT", "EXIT"])).strict()
Workpiece = model("Workpiece", line_id=field("", references="Line"),
                  serial=field("", nonempty=True, unique=True),
                  phase=field("INFEED", choices=["INFEED", "INSPECTION", "MEASURED",
                                                  "ACCEPTED", "REJECTED"])).strict()
Observation = model("Observation",
                    workpiece_id=field("", references="Workpiece", unique=True),
                    station_id=field("", references="Station"),
                    sample_no=field(1, min=1),
                    mass_mg=field(100000, min=1)).strict()

MODELS = (Line, Station, Workpiece, Observation)


@Line.validate
def tolerance(row):
    require(row.min_mass_mg <= row.max_mass_mg, "Invalid synthetic tolerance interval")
