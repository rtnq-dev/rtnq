"""Versioned synthetic fixture and single-workpiece validation process."""
from rtnq import require
from .models import Line, Station, Workpiece, Observation


def register_actions(app):
    @app.action("fixture.seed", "1")
    def seed(ctx):
        require(not any(ctx.select(definition, "id")
                        for definition in (Line, Station, Workpiece, Observation)),
                "Seed requires an empty process state")
        line = ctx.create(Line, code="LINE-001")
        ids = {}
        for position, role in enumerate(("INFEED", "INSPECT", "EXIT"), 1):
            station = ctx.create(Station, line_id=line.id,
                                 code=f"LINE-001-{role}", position=position, role=role)
            ids[role] = station.id
        return {"line_id": line.id, "stations": ids}


    def running(ctx, line_id):
        line = ctx.get(Line, line_id)
        require(line.running, "Virtual line is paused")
        return line

    def active_piece(ctx, piece_id, phase):
        piece = ctx.get(Workpiece, piece_id)
        line = running(ctx, piece.line_id)
        require(piece.phase == phase, "Invalid workpiece phase")
        return piece, line

    @app.action("line.start", "1")
    def start(ctx, line_id):
        line = ctx.get(Line, line_id)
        require(not line.running, "Line already running")
        line.running = True

    @app.action("line.pause", "1")
    def pause(ctx, line_id):
        line = running(ctx, line_id)
        line.running = False

    @app.action("piece.feed", "1")
    def feed(ctx, line_id, serial):
        running(ctx, line_id)
        require(not any(lid == line_id and phase not in ("ACCEPTED", "REJECTED")
                        for lid, phase in ctx.select(Workpiece, "line_id", "phase")),
                "Line already occupied")
        return ctx.create(Workpiece, line_id=line_id, serial=serial).id

    @app.action("piece.advance_to_inspection", "1")
    def advance(ctx, piece_id):
        piece, _ = active_piece(ctx, piece_id, "INFEED")
        piece.phase = "INSPECTION"

    @app.action("sensor.measure", "1")
    def measure(ctx, piece_id, station_id, sample_no, mass_mg):
        piece, line = active_piece(ctx, piece_id, "INSPECTION")
        station = ctx.get(Station, station_id)
        require(station.line_id == line.id and station.role == "INSPECT"
                and station.position == 2, "Invalid inspection station")
        require(type(sample_no) is int and sample_no == line.cycle + 1,
                "Sample number must equal next logical cycle")
        observation = ctx.create(Observation, workpiece_id=piece.id,
                                 station_id=station.id, sample_no=sample_no, mass_mg=mass_mg)
        piece.phase = "MEASURED"
        return observation.id

    @app.action("quality.classify", "1")
    def classify(ctx, piece_id):
        piece, line = active_piece(ctx, piece_id, "MEASURED")
        rows = [row for row in ctx.select(Observation, "workpiece_id", "sample_no", "mass_mg")
                if row[0] == piece.id]
        require(len(rows) == 1 and rows[0][1] == line.cycle + 1,
                "Expected one observation for next logical cycle")
        mass = rows[0][2]
        piece.phase = "ACCEPTED" if line.min_mass_mg <= mass <= line.max_mass_mg else "REJECTED"
        line.cycle += 1
        return piece.phase


def register_correction_policy(app):
    """Validation fixture permits only measurement corrections followed by one classification."""
    @app.correction_policy
    def review(change):
        request = change.request
        require(request["model"] == Observation.name and set(request["changes"]) == {"mass_mg"},
                "Only recorded mass may be corrected")
        require(change.target.action_id == "action:sensor.measure"
                and change.target.action_version == "1"
                and change.target.inputs["result"] == request["record_id"],
                "Correction must target the original measurement")
        suffix = app.timeline.history(after=request["target_revision"], through=request["base_revision"])
        require(len(suffix) == 1 and suffix[0].action_id == "action:quality.classify"
                and suffix[0].action_version == "1", "Only the following classification is supported")
        report = change.compare()
        require(len(report.steps) == 1 and not report.created and not report.deleted
                and not report.requires_effect_review,
                "Validation scope requires exactly one following classification")
        obs = change.original_at(revision=request["target_revision"]).get(Observation, request["record_id"])
        require(suffix[0].inputs["arguments"]["piece_id"] == obs.workpiece_id,
                "Classification must belong to the measured workpiece")
        allowed = {obs.id: {"mass_mg"}, obs.workpiece_id: {"phase"}}
        for revision in (request["target_revision"], request["base_revision"]):
            original, corrected = change.original_at(revision=revision), change.corrected_at(revision=revision)
            for definition in (Line, Station, Workpiece, Observation):
                old = {row.id: row.to_dict() for row in original.all(definition)}
                new = {row.id: row.to_dict() for row in corrected.all(definition)}
                require(old.keys() == new.keys(), "Record identities must remain unchanged")
                for key, fields in old.items():
                    require(fields.keys() == new[key].keys(), "Record shape changed")
                    require(all(fields[field] == new[key][field] or field in allowed.get(key, ())
                                for field in fields), "Unrelated process state changed")
        # Verify the expected classification explicitly, without trusting the preview label.
        final = change.corrected_at()
        piece = final.get(Workpiece, obs.workpiece_id)
        line = final.get(Line, piece.line_id)
        mass = final.get(Observation, obs.id).mass_mg
        expected = "ACCEPTED" if line.min_mass_mg <= mass <= line.max_mass_mg else "REJECTED"
        require(piece.phase == expected and line.cycle == obs.sample_no,
                "Corrected classification or cycle is invalid")
