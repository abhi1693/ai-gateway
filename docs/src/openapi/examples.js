import { fields } from "./schema";

function request({ method, route, parameters = [], requestBody }, origin) {
  const url = origin + route.replace(/\{(\w+)\}/g, "<$1>");
  const query = Object.fromEntries(
    parameters
      .filter((p) => p.in === "query" && p.required)
      .map((p) => [p.name, "<" + p.name + ">"]),
  );
  const headers = { Authorization: "Bearer <gateway-token>" };
  const json = requestBody?.content["application/json"];
  if (json) headers["Content-Type"] = "application/json";
  const multipart = requestBody?.content["multipart/form-data"];
  const form =
    multipart &&
    fields(multipart.schema)
      .filter((f) => f.required)
      .map((f) => ({
        name: f.name,
        value: f.schema.example ?? "<" + f.name + ">",
        file: f.schema.format === "binary",
      }));
  return {
    method,
    url,
    headers,
    query,
    form,
    body: json?.example,
  };
}

const quote = JSON.stringify;
const pretty = (value, indent = 0) =>
  JSON.stringify(value, null, 2).replaceAll("\n", "\n" + " ".repeat(indent));
const entries = (obj, fn, separator = "\n") =>
  Object.entries(obj)
    .map(([k, v]) => fn(k, v))
    .join(separator);
const hasQuery = (query) => Object.keys(query).length > 0;

function curl({ method, url, headers, query, body, form }) {
  const parts = ["curl --request " + method, "--url '" + url + "'"];
  for (const [name, value] of Object.entries(query))
    parts.push("--url-query '" + name + "=" + value + "'");
  for (const [name, value] of Object.entries(headers))
    parts.push("--header '" + name + ": " + value + "'");
  if (form)
    for (const f of form)
      parts.push(
        "--form '" + f.name + "=" + (f.file ? "@" : "") + f.value + "'",
      );
  if (body) parts.push("--data '" + pretty(body) + "'");
  return parts.join(" \\\n  ");
}

function python({ method, url, headers, query, body, form }) {
  const args = [quote(method), quote(url), "headers=" + pretty(headers, 4)];
  if (hasQuery(query)) args.push("params=" + pretty(query, 4));
  if (body) args.push("data='''" + pretty(body, 4) + "'''");
  if (form) {
    args.push(
      "data=" +
        quote(
          Object.fromEntries(
            form.filter((f) => !f.file).map((f) => [f.name, f.value]),
          ),
        ),
      "files={" +
        form
          .filter((f) => f.file)
          .map((f) => quote(f.name) + ": upload")
          .join(", ") +
        "}",
    );
  }
  let call =
    "response = requests.request(\n    " +
    args.join(",\n    ") +
    ",\n    allow_redirects=False,\n)";
  if (form)
    call =
      'with open("' +
      form.find((f) => f.file).value +
      '", "rb") as upload:\n    ' +
      call.replaceAll("\n", "\n    ");
  return (
    "import sys\nimport requests\n\n" +
    call +
    "\nsys.stdout.buffer.write(response.content)"
  );
}

function typescript({ method, url, headers, query, body, form }) {
  const lines = [];
  if (form)
    lines.push(
      'import { openAsBlob } from "node:fs";',
      'import { basename } from "node:path";',
      "",
    );
  lines.push("const url = new URL(" + quote(url) + ");");
  if (hasQuery(query))
    lines.push(
      "url.search = new URLSearchParams(" + pretty(query) + ").toString();",
    );
  if (form) {
    lines.push("const form = new FormData();");
    for (const f of form) {
      if (f.file) lines.push("const file = " + quote(f.value) + ";");
      lines.push(
        "form.append(" +
          quote(f.name) +
          ", " +
          (f.file ? "await openAsBlob(file), basename(file)" : quote(f.value)) +
          ");",
      );
    }
  }
  lines.push(
    "",
    "const response = await fetch(url, {",
    "  method: " + quote(method) + ",",
    "  headers: " + pretty(headers, 2) + ",",
    '  redirect: "manual",',
  );
  if (form) lines.push("  body: form,");
  if (body) lines.push("  body: JSON.stringify(" + pretty(body, 2) + "),");
  lines.push(
    "});",
    "process.stdout.write(Buffer.from(await response.arrayBuffer()));",
  );
  return lines.join("\n");
}

function php({ method, url, headers, query, body, form }) {
  const lines = ["<?php", "$url = " + quote(url) + ";"];
  if (hasQuery(query))
    lines.push(
      "$url .= '?' . http_build_query([",
      entries(query, (k, v) => "    " + quote(k) + " => " + quote(v) + ","),
      "]);",
    );
  lines.push(
    "$ch = curl_init($url);",
    "curl_setopt_array($ch, [",
    "    CURLOPT_CUSTOMREQUEST => " + quote(method) + ",",
    "    CURLOPT_HTTPHEADER => [",
    entries(headers, (k, v) => "        " + quote(k + ": " + v) + ","),
    "    ],",
  );
  if (body) lines.push("    CURLOPT_POSTFIELDS => '" + pretty(body, 4) + "',");
  if (form)
    lines.push(
      "    CURLOPT_POSTFIELDS => [",
      ...form.map(
        (f) =>
          "        " +
          quote(f.name) +
          " => " +
          (f.file ? "new CURLFile(" + quote(f.value) + ")" : quote(f.value)) +
          ",",
      ),
      "    ],",
    );
  lines.push(
    "]);",
    "if (curl_exec($ch) === false) {",
    "    throw new RuntimeException(curl_error($ch));",
    "}",
  );
  return lines.join("\n");
}

function ruby({ method, url, headers, query, form, body }) {
  const lines = ['require "net/http"', "", "uri = URI(" + quote(url) + ")"];
  if (hasQuery(query))
    lines.push(
      "uri.query = URI.encode_www_form(" +
        entries(query, (k, v) => quote(k) + " => " + quote(v), ", ") +
        ")",
    );
  lines.push(
    "request = Net::HTTP::" +
      method[0] +
      method.slice(1).toLowerCase() +
      ".new(uri)",
    entries(headers, (k, v) => "request[" + quote(k) + "] = " + quote(v)),
  );
  if (body) lines.push("request.body = '" + pretty(body) + "'");
  if (form)
    lines.push(
      "request.set_form([",
      ...form.map(
        (f) =>
          "  [" +
          quote(f.name) +
          ", " +
          (f.file
            ? "File.open(" + quote(f.value) + ', "rb")'
            : quote(f.value)) +
          "],",
      ),
      '], "multipart/form-data")',
    );
  lines.push(
    "",
    'Net::HTTP.start(uri.host, uri.port, use_ssl: uri.scheme == "https") do |http|',
    "  STDOUT.write(http.request(request).body.to_s)",
    "end",
  );
  return lines.join("\n");
}

function addGoForm(form, add) {
  add("var body bytes.Buffer", "writer := multipart.NewWriter(&body)");
  for (const f of form) {
    if (f.file)
      add(
        "file, err := os.Open(" + quote(f.value) + ")",
        "check(err)",
        "defer file.Close()",
        "part, err := writer.CreateFormFile(" +
          quote(f.name) +
          ", filepath.Base(file.Name()))",
        "check(err)",
        "_, err = io.Copy(part, file)",
        "check(err)",
      );
    else
      add(
        "check(writer.WriteField(" +
          quote(f.name) +
          ", " +
          quote(f.value) +
          "))",
      );
  }
  add("check(writer.Close())");
}

function go({ method, url, headers, query, body, form }) {
  const imports = ["io", "net/http", "os"];
  if (body) imports.push("strings");
  if (form) imports.push("bytes", "mime/multipart", "path/filepath");
  const lines = [
    "package main",
    "",
    "import (",
    ...imports
      .toSorted((a, b) => a.localeCompare(b))
      .map((name) => "    " + quote(name)),
    ")",
    "",
    "func check(err error) {",
    "    if err != nil { panic(err) }",
    "}",
    "",
    "func main() {",
  ];
  const add = (...code) => lines.push(...code.map((line) => "    " + line));
  if (form) addGoForm(form, add);
  const bodyReader = body ? "body" : "nil";
  if (body) add("body := strings.NewReader(`" + pretty(body, 4) + "`)");
  add(
    "req, err := http.NewRequest(" +
      quote(method) +
      ", " +
      quote(url) +
      ", " +
      (form ? "&body" : bodyReader) +
      ")",
    "check(err)",
  );
  if (hasQuery(query)) {
    add("query := req.URL.Query()");
    for (const [k, v] of Object.entries(query))
      add("query.Set(" + quote(k) + ", " + quote(v) + ")");
    add("req.URL.RawQuery = query.Encode()");
  }
  for (const [k, v] of Object.entries(headers))
    add("req.Header.Set(" + quote(k) + ", " + quote(v) + ")");
  if (form) add('req.Header.Set("Content-Type", writer.FormDataContentType())');
  add(
    "client := http.Client{CheckRedirect: func(*http.Request, []*http.Request) error {",
    "    return http.ErrUseLastResponse",
    "}}",
    "res, err := client.Do(req)",
    "check(err)",
    "defer res.Body.Close()",
    "_, err = io.Copy(os.Stdout, res.Body)",
    "check(err)",
  );
  return lines.join("\n") + "\n}";
}

function java({ method, url, headers, query, body, form }) {
  const lines = [
    "import java.net.URI;",
    "import java.net.http.*;",
    "import java.net.http.HttpRequest.BodyPublishers;",
  ];
  if (hasQuery(query))
    lines.push(
      "import java.net.URLEncoder;",
      "import java.nio.charset.StandardCharsets;",
    );
  if (form) lines.push("import java.nio.file.Path;", "import java.util.UUID;");
  lines.push(
    "",
    "class Example {",
    "    public static void main(String[] args) throws Exception {",
  );
  const add = (...code) => lines.push(...code.map((line) => "        " + line));
  add("String url = " + quote(url) + ";");
  let separator = "?";
  for (const [k, v] of Object.entries(query)) {
    add(
      "url += " +
        quote(separator + k + "=") +
        " + URLEncoder.encode(" +
        quote(v) +
        ", StandardCharsets.UTF_8);",
    );
    separator = "&";
  }
  if (form) {
    add(
      "Path file = Path.of(" + quote(form.find((f) => f.file).value) + ");",
      "String boundary = UUID.randomUUID().toString();",
      "var body = BodyPublishers.concat(",
    );
    for (const f of form) {
      const part = '\r\nContent-Disposition: form-data; name="' + f.name + '"';
      if (f.file)
        add(
          '    BodyPublishers.ofString("--" + boundary + ' +
            quote(part + '; filename="') +
            " + file.getFileName() + " +
            quote('"\r\nContent-Type: application/octet-stream\r\n\r\n') +
            "),",
          "    BodyPublishers.ofFile(file),",
          String.raw`    BodyPublishers.ofString("\r\n"),`,
        );
      else
        add(
          '    BodyPublishers.ofString("--" + boundary + ' +
            quote(part + "\r\n\r\n" + f.value + "\r\n") +
            "),",
        );
    }
    add(
      String.raw`    BodyPublishers.ofString("--" + boundary + "--\r\n")`,
      ");",
    );
  }
  if (body)
    add(
      'var body = BodyPublishers.ofString("""',
      "    " + pretty(body, 12),
      '    """);',
    );
  add("var request = HttpRequest.newBuilder(URI.create(url))");
  for (const [k, v] of Object.entries(headers))
    add("    .header(" + quote(k) + ", " + quote(v) + ")");
  if (form)
    add(
      '    .header("Content-Type", "multipart/form-data; boundary=" + boundary)',
    );
  add(
    "    .method(" +
      quote(method) +
      ", " +
      (body || form ? "body" : "BodyPublishers.noBody()") +
      ")",
    "    .build();",
    "var response = HttpClient.newHttpClient().send(",
    "    request, HttpResponse.BodyHandlers.ofByteArray());",
    "System.out.write(response.body());",
    "System.out.flush();",
  );
  return lines.join("\n") + "\n    }\n}";
}

export const clients = {
  cURL: ["bash", curl, ""],
  Python: ["python", python, "Requires the requests package."],
  TypeScript: ["typescript", typescript, "Run as a Node.js 24 module (.mts)."],
  PHP: ["php", php, "Requires the PHP cURL extension."],
  Go: ["go", go, ""],
  Java: ["java", java, "Requires Java 17 or later."],
  Ruby: ["ruby", ruby, ""],
};

export function example(language, data, origin) {
  const [syntax, render, note] = clients[language];
  return { syntax, code: render(request(data, origin)), note };
}
