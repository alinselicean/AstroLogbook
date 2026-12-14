from dataclasses import dataclass

CALIB_FLAGS = (
    (1, "D"),
    (2, "F"),
    (4, "B"),
    (8, "DF"),
)


def format_calib_mask(mask: int) -> str:
    """Converts a calibration bitmask (1=D, 2=F, 4=B, 8=DF) into a readable badge string."""
    parts = [label for bit, label in CALIB_FLAGS if mask & bit]
    return " ".join(parts) if parts else "-"


@dataclass
class Camera:
    name: str
    sensor_width_px: int
    sensor_height_px: int
    pixel_size_um: float
    is_mono: bool = False
    id: int | None = None


@dataclass
class Optic:
    name: str
    focal_length_mm: float
    aperture_mm: float
    reducer_factor: float = 1.0
    id: int | None = None

    @property
    def effective_focal_length(self) -> float:
        """Calculates the effective focal length accounting for the reducer/barlow factor."""
        return round(self.focal_length_mm * self.reducer_factor, 1)


@dataclass
class Filter:
    name: str
    band_type: str  # "Broadband", "Narrowband", "Dual-Band"
    id: int | None = None


@dataclass
class Rig:
    name: str
    camera_id: int
    optic_id: int
    filter_id: int | None = None
    notes: str = ""
    id: int | None = None


@dataclass
class Target:
    canonical_name: str
    common_name: str = ""
    target_type: str = "Unknown"  # "Emission Nebula", "Galaxy", "Reflection Nebula", "Cluster", "Unknown"
    ra_deg: float | None = None
    dec_deg: float | None = None
    status: str = "In Progress"   # "Planned", "In Progress", "Completed"
    notes: str = ""
    id: int | None = None
    mag: float | None = None
    major_arcmin: float | None = None

@dataclass
class Session:
    target_id: int
    session_date: str          # Format "YYYY-MM-DD" (astronomical night)
    frame_count: int
    exposure_sec: float
    total_integration_sec: float
    rig_id: int | None = None
    camera_id: int | None = None
    filter_name: str = ""
    calib_mask: int = 0        # Bitmask: 1=D, 2=F, 4=B, 8=DF
    rotation_angle: float | None = None  # CAA / rotator angle in degrees
    gain: int | None = None
    binning: int = 1                    # Sensor binning factor (1 = 1x1, 2 = 2x2, etc.)
    sensor_temp: float | None = None
    source_type: str = "FITS"  # "FITS", "MANUAL", "PLANNED"
    folder_path: str = ""
    drive_label: str = ""
    notes: str = ""
    id: int | None = None