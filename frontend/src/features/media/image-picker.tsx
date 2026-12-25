import { Dialog } from "@/ui/organisms/dialog";
import { useState } from "react";
import { ImagePlus, RefreshCw, X } from "lucide-react";
import { Button, Image } from "@/ui/atoms";
import { IconButton } from "@/ui/molecules";
import { FilePicker } from "@/ui/molecules/file-picker";
import { fileSize } from "./formats";
import type { Photo, Slot } from "./image-inputs";

type PickerProps = {
  label: string;
  slot: Slot;
  disabled: boolean;
  select: (files: File[]) => void;
  photo?: Photo;
  remove?: () => void;
  removeMask?: boolean;
};

export function ImagePicker({
  label,
  slot,
  photo,
  disabled,
  select,
  remove,
  removeMask,
}: Readonly<PickerProps>) {
  const [preview, setPreview] = useState(false);
  const picker = (
    <FilePicker
      label={"Choose " + label.toLowerCase()}
      action={(photo ? "Replace " : "Add ") + label.toLowerCase()}
      icon={photo ? RefreshCw : ImagePlus}
      compact={!!photo}
      disabled={disabled}
      multiple={!photo && slot === "references"}
      accept={slot === "mask" ? "image/png" : "image/png,image/jpeg,image/webp"}
      onPick={select}
    />
  );
  return (
    <div className={photo ? "job-photo" : "job-picker"}>
      {photo ? (
        <>
          <Button
            type="button"
            className="photo-zoom"
            aria-label={"Preview " + label.toLowerCase()}
            aria-haspopup="dialog"
            onClick={() => setPreview(true)}
          >
            <Image src={photo.url} alt={label + " preview"} />
          </Button>
          {preview && (
            <Dialog
              className="photo-dialog"
              title={label}
              closeLabel="Close preview"
              onDismiss={() => setPreview(false)}
            >
              <Image src={photo.url} alt={photo.file.name} />
            </Dialog>
          )}
          <div>
            <strong>{label}</strong>
            <span title={photo.file.name}>{photo.file.name}</span>
            <small>
              {photo.width} × {photo.height} · {fileSize(photo.file.size)}
            </small>
          </div>
          <div className="job-actions">
            {picker}
            <IconButton
              variant="quiet"
              disabled={disabled}
              icon={X}
              label={
                "Remove " +
                label.toLowerCase() +
                (removeMask ? " and mask" : "")
              }
              onClick={remove}
            />
          </div>
        </>
      ) : (
        picker
      )}
    </div>
  );
}
