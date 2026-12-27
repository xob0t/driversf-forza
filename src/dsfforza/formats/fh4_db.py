"""Readable FH4 SQLite exports and the two PC string tables used by stock cars."""

import contextlib
import math
import sqlite3
import struct
import zipfile
from dataclasses import dataclass
from pathlib import Path


def string_id(text: str) -> int:
    """Case-sensitive 32-bit string ID (checked against both EN tables)."""
    value = 0xFFFFFFFF
    for ch in text:
        value ^= ord(ch)
        value = ((value << 7) | (value >> 25)) & 0xFFFFFFFF
    return value


def _section(data: bytes, start: int, end: int) -> dict[int, str]:
    # PC STR v4: sizes exclude the 12-byte header. Byte offsets into UTF-16LE
    # follow the 8-byte ID/offset records. See research/fh4-gamedb.md.
    if start < 140 or start + 12 > end or end > len(data):
        raise ValueError("Invalid FH4 string section bounds")
    size, length, count = struct.unpack_from("<III", data, start)
    base = start + 12 + count * 8
    if size != count * 8 + length or base + length != end or length % 2:
        raise ValueError("Invalid FH4 string section length")
    result = {}
    text = data[base:end]
    for key, offset in struct.iter_unpack("<II", data[start + 12 : base]):
        if key in result or offset % 2 or offset >= length:
            raise ValueError("Invalid or duplicate FH4 string entry")
        stop = offset
        while stop < length and text[stop : stop + 2] != b"\0\0":
            stop += 2
        if stop == length:
            raise ValueError("Unterminated FH4 string")
        result[key] = text[offset:stop].decode("utf-16-le")
    return result


def parse_strings(data: bytes, table: str) -> dict[int, str]:
    """Join the localized and symbolic sections by ID, independent of file order."""
    if len(data) < 140 or data[:2] != b"\x00\x04" or data[2:130].rstrip(b"\0") != table.encode("ascii"):
        raise ValueError(f"Expected FH4 {table}.str")
    count, values, keys = struct.unpack_from("<HII", data, 130)
    if count != 2:
        raise ValueError(f"Expected paired FH4 strings in {table}")
    texts = _section(data, values, keys)
    labels = _section(data, keys, len(data))
    if texts.keys() != labels.keys() or any(string_id(label) != key for key, label in labels.items()):
        raise ValueError(f"Inconsistent FH4 string IDs in {table}")
    return texts


class Strings:
    def __init__(self, archive: Path):
        with zipfile.ZipFile(archive) as z:
            self.tables = {
                table: parse_strings(z.read(table + ".str"), table) for table in ("Data_Car", "List_CarMake")
            }

    def resolve(self, table, ref, label):
        if ref is None:
            key = string_id(label)
        elif isinstance(ref, str) and ref.startswith("_&"):
            # FH4 packs two 32-bit IDs, unlike the older LSB2 files.
            if not ref[2:].isascii() or not ref[2:].isdecimal():
                raise ValueError(f"Invalid FH4 reference for {label}")
            upper, key = divmod(int(ref[2:]), 1 << 32)
            if upper != string_id(table):
                raise ValueError(f"Wrong string table for {label} in {table}")
        elif isinstance(ref, str):
            return ref.strip()
        else:
            raise ValueError(f"Invalid string reference for {label}")
        if key not in self.tables[table]:
            raise ValueError(f"Missing {table} string for {label}")
        return self.tables[table][key].strip()

    def names(self, car: sqlite3.Row, *, make=None, model=None) -> tuple[str, str, str]:
        fields = {k.lower(): value for k, value in dict(car).items()}
        ordinal = fields["id"]
        make = make or self.resolve("List_CarMake", fields.get("makename"), f"IDS_DisplayName_{fields.get('makeid')}")
        model = model or self.resolve("Data_Car", fields.get("displayname"), f"IDS_DisplayName_{ordinal}")
        short = self.resolve("Data_Car", fields.get("modelshort"), f"IDS_ModelShort_{ordinal}")
        if not make or not model:
            raise ValueError(f"Missing FH4 manufacturer or model for {ordinal}")
        return make, model, short


@contextlib.contextmanager
def connect(path: Path):
    with path.open("rb") as stream:
        head = stream.read(16)
    if head != b"SQLite format 3\0":
        from dsfforza.formats import fh4_gamedb_crypto

        path = fh4_gamedb_crypto.ensure_decrypted(path)
    with contextlib.closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA trusted_schema=OFF")
        columns = _columns(db, "Data_Car")
        required = {"id", "medianame", "year"} | {
            side + field for side in ("front", "rear") for field in ("tirewidthmm", "tireaspect", "wheeldiameterin")
        }
        if missing := required - columns:
            raise ValueError(f"{path.name}: missing Data_Car fields {sorted(missing)}")
        yield db


def _columns(db, table):
    return {r[1].lower() for r in db.execute(f"PRAGMA table_info({table})")}


def has_powertrain(db):
    # The older disc exports also have List_UpgradeMotor. Require the FH4
    # seasonal tyre fields and car flags before enabling PC-only readers.
    return (
        {"isopenwheel", "visibleonlyifowned"} <= _columns(db, "Data_Car")
        and {"wettiremodelname", "snowtiremodelname"} <= _columns(db, "List_UpgradeTireCompound")
        and {"motorid", "ordinal", "isstock"} <= _columns(db, "List_UpgradeMotor")
        and {"motorid", "numrpmentriesarray", "torquecurvefullthrottleid"} <= _columns(db, "Data_Motor")
        and "engineid" in _columns(db, "List_UpgradeEngine")
        and "drivetrainid" in _columns(db, "Data_Drivetrain")
        and {"torquecurveid", "numtorquevalues"} <= _columns(db, "List_TorqueCurve")
    )


def car_row(db, media, ordinal):
    rows = db.execute("SELECT * FROM Data_Car WHERE Id=? AND MediaName=? COLLATE NOCASE", (ordinal, media)).fetchall()
    if len(rows) != 1:
        raise ValueError(f"No unique Data_Car match for {media} ordinal {ordinal}")
    if type(rows[0]["Year"]) is not int or rows[0]["Year"] <= 0:
        raise ValueError(f"Invalid Data_Car year for {media}")
    return rows[0]


def maker_icons(db, media: str, ordinal: int) -> tuple[str, ...]:
    """The car's UI artwork, large first. Partial exports may omit the maker table."""
    columns = _columns(db, "List_CarMake")
    icons = [field for field in ("IconPathLarge", "IconPath") if field.lower() in columns]
    if not icons or "id" not in columns or "makeid" not in _columns(db, "Data_Car"):
        return ()
    car = car_row(db, media, ordinal)
    row = db.execute(f"SELECT {', '.join(icons)} FROM List_CarMake WHERE ID=?", (car["MakeID"],)).fetchone()
    return tuple(path for path in row or () if isinstance(path, str) and path)


@dataclass(frozen=True)
class AxleLayout:
    """Stock tyre face spans, axle locations, body origin Y and stock ride heights in metres."""

    front_outer: float
    rear_outer: float
    wheelbase: float
    mid_z: float
    middle_z: float | None = None
    mid_y: float = 0.0
    front_ride_height: float | None = None
    rear_ride_height: float | None = None


def _ride_heights(db, body_cols, body_id, ordinal):
    """ForzaTech showroom (FH1 0x8265BE18) and driving equilibrium (0x82BF6904) use
    List_SpringDamperPhysics.DefRideHeight when present, else Data_CarBody.Model*StockRideHeight."""
    front = rear = None
    if {"modelfrontstockrideheight", "modelrearstockrideheight"} <= body_cols:
        row = db.execute(
            "SELECT ModelFrontStockRideHeight, ModelRearStockRideHeight FROM Data_CarBody WHERE Id=?",
            (body_id,),
        ).fetchone()
        if row is not None:
            front, rear = row
    spring_cols = _columns(db, "List_UpgradeSpringDamper")
    phys_cols = _columns(db, "List_SpringDamperPhysics")
    if {"ordinal", "isstock", "frontspringdamperphysicsid", "rearspringdamperphysicsid"} <= spring_cols and {
        "springdamperphysicsid",
        "defrideheight",
    } <= phys_cols:
        rows = db.execute(
            "SELECT sf.DefRideHeight, sr.DefRideHeight "
            "FROM List_UpgradeSpringDamper u "
            "LEFT JOIN List_SpringDamperPhysics sf ON sf.SpringDamperPhysicsID=u.FrontSpringDamperPhysicsID "
            "LEFT JOIN List_SpringDamperPhysics sr ON sr.SpringDamperPhysicsID=u.RearSpringDamperPhysicsID "
            "WHERE u.Ordinal=? AND u.IsStock=1",
            (ordinal,),
        ).fetchall()
        if len(rows) > 1:
            raise ValueError(f"Expected one stock FH4 spring damper row for ordinal {ordinal}")
        if rows:
            if rows[0][0] is not None:
                front = rows[0][0]
            if rows[0][1] is not None:
                rear = rows[0][1]
    if front is None and rear is None:
        return None, None
    if not all(isinstance(v, (int, float)) and math.isfinite(v) for v in (front, rear)) or min(front, rear) <= 0:
        raise ValueError(f"Invalid FH4 stock ride heights for ordinal {ordinal}")
    return float(front), float(rear)


def axle_layout(db, ordinal):
    """Read the stock body independently of optional powertrain tables."""
    body_cols = _columns(db, "Data_CarBody")
    required = {"id", "modelfronttrackouter", "modelreartrackouter", "modelwheelbase", "bottomcenterwheelbaseposz"}
    if not required <= body_cols or not {"ordinal", "isstock", "carbodyid"} <= _columns(db, "List_UpgradeCarBody"):
        return None
    y_col = "b.BottomCenterWheelbasePosy" if "bottomcenterwheelbaseposy" in body_cols else "0.0"
    rows = db.execute(
        f"SELECT b.Id, b.ModelFrontTrackOuter, b.ModelRearTrackOuter, b.ModelWheelbase, "
        f"b.BottomCenterWheelbasePosZ, {y_col} "
        "FROM Data_CarBody b JOIN List_UpgradeCarBody u ON u.CarBodyID=b.Id WHERE u.Ordinal=? AND u.IsStock=1",
        (ordinal,),
    ).fetchall()
    if len(rows) != 1:
        raise ValueError(f"Expected one stock FH4 body for ordinal {ordinal}")
    body_id, front, rear, wheelbase, z, y = rows[0]
    if (
        not all(isinstance(v, (int, float)) and math.isfinite(v) for v in (front, rear, wheelbase, z, y))
        or min(front, rear, wheelbase) <= 0
    ):
        raise ValueError(f"Invalid FH4 stock wheel dimensions for ordinal {ordinal}")
    middle = _middle_axle(db, body_id, ordinal, wheelbase, z)
    front_h, rear_h = _ride_heights(db, body_cols, body_id, ordinal)
    return AxleLayout(front, rear, wheelbase, z, middle, float(y), front_h, rear_h)


def _middle_axle(db, body_id, ordinal, wheelbase, z):
    if not {"id", "dummyaxleinrear", "dummyaxlewheelbase"} <= _columns(db, "Data_CarBody_DummyAxle"):
        return None
    rows = db.execute(
        "SELECT DummyAxleInRear, DummyAxleWheelbase FROM Data_CarBody_DummyAxle WHERE Id=?", (body_id,)
    ).fetchall()
    if not rows:
        return None
    if len(rows) != 1:
        raise ValueError(f"Multiple FH4 dummy axles for ordinal {ordinal}")
    rear, distance = rows[0]
    # Both six-wheelers specify a rear extra axle, measured from the front.
    if (
        rear != 1
        or not isinstance(distance, (int, float))
        or not math.isfinite(distance)
        or not 0 < distance < wheelbase
    ):
        raise ValueError(f"Unsupported FH4 dummy axle for ordinal {ordinal}")
    return z - wheelbase / 2 + distance


def axle(car, side):
    size = (car[side + "TireWidthMM"], car[side + "TireAspect"], car[side + "WheelDiameterIN"])
    if not all(isinstance(v, (int, float)) and v > 0 and (isinstance(v, int) or v.is_integer()) for v in size):
        raise ValueError(f"Invalid {side} tyre for {car['MediaName']}: {size}")
    return tuple(map(int, size))


def dimensions(db, car):
    cols = _columns(db, "List_UpgradeTireCompound")
    model = None
    if "tiremodelname" in cols:
        if not {"ordinal", "isstock"} <= cols:
            raise ValueError("List_UpgradeTireCompound needs Ordinal and IsStock")
        rows = db.execute(
            "SELECT TireModelName FROM List_UpgradeTireCompound WHERE Ordinal=? AND IsStock=1", (car["Id"],)
        ).fetchall()
        if len(rows) > 1:
            raise ValueError(f"Multiple stock tyre rows for {car['MediaName']}")
        if rows:
            model = rows[0][0]
    return car["Year"], axle(car, "Front"), axle(car, "Rear"), model


# Preserve the source columns and units. Only follow relationships present in
# the supplied export. These are inputs for #924, not DSF handling constants.
# Confirmed on the Steam export (research/fh4-import.md, Full export).
# The four EVs link to the torque curve through Data_Motor instead of a camshaft.
_LINKS = (
    ("List_UpgradeTireCompound", "Ordinal", "Data_Car", "Id"),
    ("List_TireCompound", "TireCompoundID", "List_UpgradeTireCompound", "TireCompoundID"),
    ("List_UpgradeCarBody", "Ordinal", "Data_Car", "Id"),
    ("Data_CarBody", "Id", "List_UpgradeCarBody", "CarBodyID"),
    ("List_UpgradeCarBodyWeight", "CarBodyID", "List_UpgradeCarBody", "CarBodyID"),
    ("List_UpgradeEngine", "Ordinal", "Data_Car", "Id"),
    ("Data_Engine", "EngineID", "List_UpgradeEngine", "EngineID"),
    ("List_UpgradeEngineCamshaft", "EngineID", "List_UpgradeEngine", "EngineID"),
    ("List_TorqueCurve", "TorqueCurveID", "List_UpgradeEngineCamshaft", "TorqueCurveFullThrottleID"),
    ("List_UpgradeMotor", "Ordinal", "Data_Car", "Id"),
    ("Data_Motor", "MotorID", "List_UpgradeMotor", "MotorID"),
    ("List_UpgradeMotorParts", "MotorID", "List_UpgradeMotor", "MotorID"),
    ("List_TorqueCurve", "TorqueCurveID", "Data_Motor", "TorqueCurveFullThrottleID"),
    ("List_UpgradeDrivetrain", "Ordinal", "Data_Car", "Id"),
    ("Data_Drivetrain", "DrivetrainID", "List_UpgradeDrivetrain", "DrivetrainID"),
    ("List_UpgradeDrivetrainTransmission", "DrivetrainID", "List_UpgradeDrivetrain", "DrivetrainID"),
    ("List_UpgradeDrivetrainDifferential", "DrivetrainID", "List_UpgradeDrivetrain", "DrivetrainID"),
)


def _stock_rows(db, table, field, keys):
    cols = _columns(db, table)
    if field.lower() not in cols:
        if table.startswith("Data_") and "id" in cols:
            field = "Id"
        else:
            return []
    if table.startswith("List_Upgrade") and "isstock" not in cols:
        return []
    stock = " AND IsStock=1" if "isstock" in cols else ""
    # Table and field names only come from _LINKS. Bind all row values.
    sql = f"SELECT * FROM {table} WHERE {field}=?{stock}"
    return [r for key in keys for r in db.execute(sql, (key,))]


def source_rows(db, car):
    """Report available source rows, retaining multiple matches and omitting blobs."""
    rows = {"Data_Car": [car]}
    for table, field, parent, parent_id in _LINKS:
        keys = {}
        for row in rows.get(parent, []):
            if parent_id.lower() in set(map(str.lower, row.keys())) and row[parent_id] is not None:
                keys[row[parent_id]] = None
        if keys and (matches := _stock_rows(db, table, field, keys)):
            rows.setdefault(table, []).extend(matches)
    return {
        table: [{k: v for k, v in dict(r).items() if not isinstance(v, bytes)} for r in group]
        for table, group in rows.items()
    }
