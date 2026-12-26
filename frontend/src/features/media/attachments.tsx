import { useState } from "react";
import { draftRows } from "@/ui/draft-rows";
import { FileText, Paperclip, X } from "lucide-react";
import { Icon } from "@/ui/atoms";
import { IconButton } from "@/ui/molecules";
import { FilePicker } from "@/ui/molecules/file-picker";
import {
  documents,
  extension,
  fileSize,
  fileTypes,
  validFilename,
  filenameHelp,
} from "./formats";

export function Attachments({
  files,
  setFiles,
  error,
  disabled,
}: Readonly<{
  files: File[];
  setFiles: (files: File[]) => void;
  error: (value: string) => void;
  disabled: boolean;
}>) {
  const [rows] = useState(draftRows);
  function add(next: File[]) {
    if (
      next.length > 6 ||
      next.reduce((n, f) => n + f.size, 0) > 5 * 1024 * 1024
    )
      return error("Attach up to six files totaling 5 MiB.");
    for (const file of next) {
      if (!file.size) return error(file.name + " is empty.");
      if (!validFilename(file.name)) return error(filenameHelp);
      const ext = extension(file);
      if (!Object.hasOwn(fileTypes, ext) && !Object.hasOwn(documents, ext))
        return error("Unsupported file type for " + file.name + ".");
    }
    setFiles(next);
  }
  return (
    <div className="wide job-attachments">
      <div className="job-actions">
        <FilePicker
          multiple
          label="Attachments"
          action="Attach files"
          icon={Paperclip}
          accept={[...Object.keys(documents), ...Object.keys(fileTypes)]
            .map((v) => "." + v)
            .join(",")}
          disabled={disabled}
          onPick={(picked) => add([...files, ...picked])}
        />
        <small>Up to 6 files · 5 MiB total</small>
      </div>
      <small>
        PDF, Word, Excel, CSV, TSV, text, Markdown, JSON, images, WAV, MP3 or
        MP4. Documents send extracted text only.
      </small>
      {files.length > 0 && (
        <ul>
          {files.map((f, i) => (
            <li key={rows.key(f)}>
              <Icon icon={FileText} />
              <span>{f.name}</span>
              <small>{fileSize(f.size)}</small>
              <IconButton
                variant="quiet"
                icon={X}
                label={"Remove " + f.name}
                disabled={disabled}
                onClick={() => setFiles(files.filter((_, n) => n !== i))}
              />
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
