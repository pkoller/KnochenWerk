#!/usr/bin/env python3
"""Strip personal data from a customer's CT scan before segmentation.

Usage:
    python tools/anonymize_dicom.py <input_dir> <output_dir> [--case-id KW-0042]

Run this yourself, on the raw customer data, BEFORE any AI-assisted
segmentation session sees the scan. Point the session at <output_dir> only.

How it works
------------
Whitelist, not blacklist: every output file is built from scratch and receives
only the attributes listed in KEEP (image geometry, pixel data, a few scan
parameters). Everything else is dropped — patient name, birth date, patient ID,
sex, age, addresses, physician and hospital names, dates and times, accession
numbers, free-text descriptions, comments and all private vendor tags. All UIDs
are replaced with fresh random ones. Output files get neutral names
(series_01/0001.dcm), because folder and file names on hospital CDs often
contain the patient's name.

Only plain CT image slices are kept. Dose reports, screenshots, scout images
and any series with fewer than --min-slices images are skipped, since those are
the objects that typically have the patient's name burned into the picture.

Nothing identifying is printed: no source paths, no original values. After
writing, the output is re-read and checked against the original identifiers;
if any of them is still present the output is deleted and the script fails.

Limits
------
* Text burned into the pixels of a regular CT slice cannot be detected
  automatically. It is rare for diagnostic CT, but look at one slice per series
  before handing the data on.
* The image data itself stays health data. For head scans the face can be
  reconstructed from the surface, so those are never fully anonymous.
* The original files are not touched. Deleting them on schedule is still up to
  you.

Requires: pip install pydicom
"""

import argparse
import secrets
import shutil
import sys
from collections import Counter, defaultdict
from pathlib import Path

try:
    import pydicom
    from pydicom.dataset import Dataset, FileMetaDataset
    from pydicom.errors import InvalidDicomError
    from pydicom.uid import PYDICOM_IMPLEMENTATION_UID, generate_uid
except ImportError:
    sys.exit("pydicom is not installed. Run: pip install pydicom")

CT_IMAGE_STORAGE = "1.2.840.10008.5.1.4.1.1.2"

# The only attributes copied from the original file.
KEEP = [
    # what kind of image this is
    "ImageType", "Modality", "BodyPartExamined", "ImageLaterality", "Laterality",
    # pixel data and how to read it
    "SamplesPerPixel", "PhotometricInterpretation", "PlanarConfiguration",
    "Rows", "Columns", "BitsAllocated", "BitsStored", "HighBit",
    "PixelRepresentation", "PixelPaddingValue", "PixelData",
    "RescaleIntercept", "RescaleSlope", "RescaleType",
    "WindowCenter", "WindowWidth",
    # geometry
    "PixelSpacing", "SliceThickness", "SpacingBetweenSlices",
    "ImagePositionPatient", "ImageOrientationPatient", "SliceLocation",
    "PatientPosition", "GantryDetectorTilt",
    # ordering
    "SeriesNumber", "AcquisitionNumber", "InstanceNumber",
    # scan parameters that help pick the right series
    "KVP", "ConvolutionKernel",
]

# Attributes whose original values must not survive anywhere in the output.
IDENTIFIERS = [
    "PatientName", "PatientID", "PatientBirthDate", "OtherPatientIDs",
    "OtherPatientNames", "PatientBirthName", "PatientMotherBirthName",
    "PatientAddress", "PatientTelephoneNumbers", "AccessionNumber",
    "ReferringPhysicianName", "PerformingPhysicianName", "OperatorsName",
    "InstitutionName", "InstitutionAddress", "StudyID",
    "StudyInstanceUID", "SeriesInstanceUID", "SOPInstanceUID",
]

# ImageType values that mark scouts, dose reports and screenshots.
SKIP_IMAGE_TYPE_WORDS = ("LOCALIZER", "SCOUT", "SCREEN", "DOSE", "PROT", "REPORT")

# Value types that can hold free text (numbers and UIDs are checked separately).
TEXT_VRS = {"AE", "CS", "DA", "DT", "LO", "LT", "PN", "SH", "ST", "TM", "UC", "UT"}

HEAD_WORDS = ("HEAD", "SKULL", "BRAIN", "FACE", "NECK", "SINUS", "ORBIT", "JAW")


def read_all(input_dir):
    """Read the header of every CT slice under input_dir.

    Returns (list of (path, header), skip reasons). Pixel data is loaded later,
    one file at a time, so large studies do not have to fit into memory.
    """
    kept, skipped = [], Counter()
    for path in sorted(input_dir.rglob("*")):
        if not path.is_file():
            continue
        if path.name.upper() == "DICOMDIR":
            skipped["DICOMDIR index file"] += 1
            continue
        try:
            ds = pydicom.dcmread(path, stop_before_pixels=True)
        except (InvalidDicomError, OSError, ValueError, AttributeError):
            skipped["not a DICOM file"] += 1
            continue
        except Exception:
            skipped["unreadable DICOM file"] += 1
            continue

        if str(ds.get("SOPClassUID", "")) != CT_IMAGE_STORAGE:
            skipped["not a plain CT image (report, screenshot, other modality)"] += 1
        elif "Rows" not in ds or "Columns" not in ds:
            skipped["no image data"] += 1
        elif str(ds.get("BurnedInAnnotation", "")).upper() == "YES":
            skipped["marked as having text burned into the image"] += 1
        elif any(word in str(value).upper()
                 for value in ds.get("ImageType", [])
                 for word in SKIP_IMAGE_TYPE_WORDS):
            skipped["scout image, dose report or screenshot"] += 1
        else:
            kept.append((path, ds))
    return kept, skipped


def collect_identifiers(datasets):
    """Original identifying values, as text fragments to search the output for."""
    found = set()
    for ds in datasets:
        for keyword in IDENTIFIERS:
            if keyword not in ds:
                continue
            value = ds[keyword].value
            values = value if isinstance(value, (list, pydicom.multival.MultiValue)) else [value]
            for item in values:
                text = str(item).strip()
                # A person name "Doe^John" must not survive as a whole or in parts.
                for part in [text] + text.replace("^", " ").replace("=", " ").split():
                    if len(part) >= 4:
                        found.add(part)
    return found


def slice_sort_key(ds):
    position = ds.get("ImagePositionPatient")
    orientation = ds.get("ImageOrientationPatient")
    if position is not None and orientation is not None and len(orientation) == 6:
        r, c = [float(v) for v in orientation[:3]], [float(v) for v in orientation[3:]]
        normal = (r[1] * c[2] - r[2] * c[1], r[2] * c[0] - r[0] * c[2], r[0] * c[1] - r[1] * c[0])
        return (0, sum(float(p) * n for p, n in zip(position, normal)))
    return (1, float(ds.get("InstanceNumber", 0) or 0))


def build_clean(ds, case_id, study_uid, series_uid, frame_uid, instance_number):
    clean = Dataset()
    for keyword in KEEP:
        if keyword in ds:
            clean[keyword] = ds[keyword]

    sop_uid = generate_uid()
    clean.SOPClassUID = CT_IMAGE_STORAGE
    clean.SOPInstanceUID = sop_uid
    clean.StudyInstanceUID = study_uid
    clean.SeriesInstanceUID = series_uid
    clean.FrameOfReferenceUID = frame_uid
    clean.InstanceNumber = instance_number

    # Mandatory attributes, filled with the case ID or left empty.
    clean.PatientName = case_id
    clean.PatientID = case_id
    clean.PatientBirthDate = ""
    clean.PatientSex = ""
    clean.StudyDate = ""
    clean.StudyTime = ""
    clean.AccessionNumber = ""
    clean.ReferringPhysicianName = ""
    clean.StudyID = ""
    clean.PatientIdentityRemoved = "YES"
    clean.DeidentificationMethod = "Knochenwerk whitelist v1"

    meta = FileMetaDataset()
    meta.MediaStorageSOPClassUID = CT_IMAGE_STORAGE
    meta.MediaStorageSOPInstanceUID = sop_uid
    meta.TransferSyntaxUID = ds.file_meta.TransferSyntaxUID
    meta.ImplementationClassUID = PYDICOM_IMPLEMENTATION_UID
    clean.file_meta = meta
    clean.preamble = b"\0" * 128
    return clean


def save(clean, path):
    try:
        clean.save_as(path, enforce_file_format=True)   # pydicom 3
    except TypeError:
        clean.save_as(path, write_like_original=False)  # pydicom 2


def verify(output_dir, identifiers):
    """Re-read the output. Returns a list of problems (empty if clean)."""
    allowed = set(KEEP) | {
        "SOPClassUID", "SOPInstanceUID", "StudyInstanceUID", "SeriesInstanceUID",
        "FrameOfReferenceUID", "PatientName", "PatientID", "PatientBirthDate",
        "PatientSex", "StudyDate", "StudyTime", "AccessionNumber",
        "ReferringPhysicianName", "StudyID", "PatientIdentityRemoved",
        "DeidentificationMethod",
    }
    needles = [text.lower() for text in identifiers]
    problems = Counter()
    for path in output_dir.rglob("*.dcm"):
        ds = pydicom.dcmread(path, stop_before_pixels=True)
        for element in ds:
            if element.tag.is_private or element.keyword not in allowed:
                problems["unexpected attribute in output"] += 1
            elif element.VR == "UI":
                # UIDs are freshly generated; they must simply differ from the originals.
                if str(element.value) in identifiers:
                    problems["original UID still present in output"] += 1
            elif element.VR in TEXT_VRS:
                text = str(element.value).lower()
                if any(needle in text for needle in needles):
                    problems["original identifier still present in output"] += 1
        if str(ds.file_meta.get("MediaStorageSOPInstanceUID", "")) in identifiers:
            problems["original UID still present in output"] += 1
    return problems


def main():
    parser = argparse.ArgumentParser(description="Strip personal data from a CT scan (DICOM).")
    parser.add_argument("input_dir", type=Path, help="folder with the customer's original scan")
    parser.add_argument("output_dir", type=Path, help="new, empty folder for the cleaned scan")
    parser.add_argument("--case-id", help="neutral order reference, e.g. KW-0042 (default: random)")
    parser.add_argument("--min-slices", type=int, default=10,
                        help="skip series with fewer images than this (default: 10)")
    args = parser.parse_args()

    input_dir, output_dir = args.input_dir.resolve(), args.output_dir.resolve()
    if not input_dir.is_dir():
        sys.exit("Input folder does not exist.")
    if output_dir == input_dir or input_dir in output_dir.parents or output_dir in input_dir.parents:
        sys.exit("Output folder must be separate from the input folder, not inside or around it.")
    if output_dir.exists() and any(output_dir.iterdir()):
        sys.exit("Output folder is not empty. Use a new folder.")

    case_id = args.case_id or "KW-" + secrets.token_hex(4).upper()

    found, skipped = read_all(input_dir)
    identifiers = collect_identifiers([header for _, header in found])
    if any(text.lower() in case_id.lower() for text in identifiers):
        sys.exit("The case ID contains one of the patient's identifiers. Choose a neutral one.")

    series = defaultdict(list)
    for path, header in found:
        series[str(header.get("SeriesInstanceUID", ""))].append((path, header))
    for uid in [uid for uid, items in series.items() if len(items) < args.min_slices]:
        skipped[f"series with fewer than {args.min_slices} images"] += len(series.pop(uid))

    if not series:
        print("No usable CT series found. Nothing written.")
        for reason, count in skipped.most_common():
            print(f"  skipped {count:5d}  {reason}")
        sys.exit(1)

    study_uid, frame_uids = generate_uid(), {}
    ordered = sorted(series.values(), key=lambda items: -len(items))
    written, head_scan, rows = 0, False, []
    output_dir.mkdir(parents=True, exist_ok=True)
    try:
        for index, items in enumerate(ordered, start=1):
            series_uid = generate_uid()
            series_dir = output_dir / f"series_{index:02d}"
            series_dir.mkdir()
            items.sort(key=lambda item: slice_sort_key(item[1]))
            for number, (path, _) in enumerate(items, start=1):
                ds = pydicom.dcmread(path)
                frame_key = str(ds.get("FrameOfReferenceUID", "")) or f"series-{index}"
                frame_uid = frame_uids.setdefault(frame_key, generate_uid())
                clean = build_clean(ds, case_id, study_uid, series_uid, frame_uid, number)
                save(clean, series_dir / f"{number:04d}.dcm")
                written += 1
            first = items[0][1]
            body_part = str(first.get("BodyPartExamined", "")).upper()
            head_scan = head_scan or any(word in body_part for word in HEAD_WORDS)
            rows.append((series_dir.name, len(items), first.get("Rows", "?"), first.get("Columns", "?"),
                         first.get("SliceThickness", "?"), first.get("ConvolutionKernel", "?")))

        problems = verify(output_dir, identifiers)
    except Exception as error:
        shutil.rmtree(output_dir, ignore_errors=True)
        sys.exit(f"Failed ({type(error).__name__}). Output deleted, nothing was kept.")

    if problems:
        shutil.rmtree(output_dir, ignore_errors=True)
        for reason, count in problems.items():
            print(f"  PROBLEM in {count} file(s): {reason}")
        sys.exit("Verification failed. Output deleted, nothing was kept.")

    print(f"Case ID: {case_id}")
    print(f"Wrote {written} slices in {len(rows)} series:")
    for name, count, height, width, thickness, kernel in rows:
        print(f"  {name}  {count:4d} slices  {height}x{width}  slice {thickness} mm  kernel {kernel}")
    for reason, count in skipped.most_common():
        print(f"  skipped {count:5d}  {reason}")
    print("Verification passed: only whitelisted attributes, no original identifiers in the output.")
    print("Still to do by eye: check one slice per series for text burned into the image.")
    if head_scan:
        print("WARNING: this looks like a head scan. A face can be reconstructed from it, "
              "so the image data itself is identifying.")


if __name__ == "__main__":
    main()
