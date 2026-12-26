const { componentTest, expect } = require("./component.cjs");
const test = componentTest("media-fixture.tsx");

test("the supplied transcript stays readable and spans the recording", async ({
  page,
}) => {
  const audio = page.getByLabel("Generated audio", { exact: true });
  await expect(audio).toHaveAttribute("controls", "");
  await expect
    .poll(() =>
      audio.evaluate((el) => {
        const cue = el.textTracks[0]?.cues?.[0];
        return (
          cue && [cue.startTime, cue.endTime, cue.getCueAsHTML().textContent]
        );
      }),
    )
    .toEqual([0, 1, "Research & <test>"]);
  await page.getByText("Transcript", { exact: true }).click();
  await expect(
    page.getByText("Research & <test>", { exact: true }),
  ).toBeVisible();
  await page.getByRole("button", { name: "Another result" }).click();
  await expect(audio.locator("track")).toHaveCount(0);
  await expect(page.getByText("Transcript", { exact: true })).toHaveCount(0);
});

test("video captions remain local and follow the same result after reordering", async ({
  page,
}) => {
  const video = page.getByLabel("Generated video", { exact: true });
  await expect(video).toHaveAttribute("controls", "");
  await expect(video.locator("track")).toHaveCount(0);
  const input = page.getByLabel("Add captions (.vtt)");
  await expect(input).toBeVisible();
  for (const invalid of ["Not a caption file", "WEBVTT\n\n"]) {
    await input.setInputFiles({
      name: "bad.vtt",
      mimeType: "text/vtt",
      buffer: Buffer.from(invalid),
    });
    await expect(page.getByRole("alert")).toHaveText(
      "Choose a valid WebVTT caption file.",
    );
    await input.setInputFiles([]);
    await expect(page.getByRole("alert")).toHaveCount(0);
  }
  await input.setInputFiles({
    name: "clip.vtt",
    mimeType: "text/vtt",
    buffer: Buffer.from(
      "WEBVTT\n\n00:00:00.000 --> 00:00:02.000\nA door opens.\n\n",
    ),
  });
  await expect(page.getByRole("alert")).toHaveCount(0);
  const track = video.locator('track[kind="captions"]');
  await expect(track).toHaveAttribute("src", /^blob:/);
  await expect
    .poll(() => video.evaluate((el) => el.textTracks[0]?.cues?.[0]?.text))
    .toBe("A door opens.");
  const url = await track.getAttribute("src");
  await page.getByRole("button", { name: "Reverse" }).click();
  await expect(track).toHaveAttribute("src", url);
  await page.getByRole("button", { name: "Another result" }).click();
  await expect(video).toHaveCount(0);
  await expect
    .poll(() =>
      page.evaluate(async (uri) => {
        try {
          await fetch(uri);
          return true;
        } catch {
          return false;
        }
      }, url),
    )
    .toBe(false);
});

test("an audio result without a script accepts local captions and shows readable cues", async ({
  page,
}) => {
  await page.getByRole("button", { name: "Another result" }).click();
  const input = page.getByLabel("Add captions (.vtt)");
  await expect(input).toBeVisible({ timeout: 2000 });
  await input.setInputFiles({
    name: "speech.vtt",
    mimeType: "text/vtt",
    buffer: Buffer.from(
      "WEBVTT\n\n00:00:00.000 --> 00:00:00.500\nHello\n\n00:00:00.500 --> 00:00:01.000\nWorld\n\n",
    ),
  });
  await page.getByText("Transcript", { exact: true }).click();
  await expect(page.getByText("Hello World", { exact: true })).toBeVisible();
  await input.setInputFiles([]);
  await expect(page.getByText("Transcript", { exact: true })).toHaveCount(0);
  await expect(page.locator("audio track")).toHaveCount(0);
});

test("disabling captions as the file loads clears the previous transcript", async ({
  page,
}) => {
  await page.getByRole("button", { name: "Another result" }).click();
  const input = page.getByLabel("Add captions (.vtt)");
  const upload = (text) =>
    input.setInputFiles({
      name: "speech.vtt",
      mimeType: "text/vtt",
      buffer: Buffer.from(
        "WEBVTT\n\n00:00:00.000 --> 00:00:00.500\n" + text + "\n\n",
      ),
    });
  await upload("First track");
  await page.getByText("Transcript", { exact: true }).click();
  await expect(page.getByText("First track", { exact: true })).toBeVisible();
  await page.locator("audio").evaluate((audio) => {
    audio.addEventListener(
      "load",
      (event) => {
        if (event.target instanceof HTMLTrackElement)
          event.target.track.mode = "disabled";
      },
      true,
    );
  });
  await upload("New track");
  await expect
    .poll(() => page.locator("audio track").evaluate((el) => el.track.mode))
    .toBe("disabled");
  await expect(page.getByText("Transcript", { exact: true })).toHaveCount(0);
  await expect(page.getByText("First track", { exact: true })).toHaveCount(0);
});

test("multiple images edit the selected file", async ({ page }) => {
  await page.getByRole("button", { name: "Edit image 2" }).click();
  await expect(page.getByRole("status")).toHaveText("ai-gateway-photos-2.png");
  await expect(
    page.getByRole("link", { name: "Download PNG 1" }),
  ).toHaveAttribute("download", "ai-gateway-photos-1.png");
});
