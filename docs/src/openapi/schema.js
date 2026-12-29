export function typeName(s) {
  if (s.anyOf) return s.anyOf.map(typeName).join(" or ");
  if (s.items) return typeName(s.items) + "[]";

  return s.format || s.type || "any";
}

export function fields(s) {
  if (s.anyOf) return s.anyOf.flatMap(fields);
  if (s.items) return fields(s.items);
  if (s.properties)
    return Object.entries(s.properties).map(([name, schema]) => ({
      name,
      schema,
      required: s.required?.includes(name),
    }));
  if (typeof s.additionalProperties === "object")
    return [{ name: "<key>", schema: s.additionalProperties }];
  return [];
}

export function constraints(s) {
  const labels = {
    minimum: "Minimum",
    exclusiveMinimum: "Greater than",
    exclusiveMaximum: "Less than",
    maximum: "Maximum",
    minLength: "Min length",
    maxLength: "Max length",

    minItems: "Min items",
    maxItems: "Max items",
    maxProperties: "Max properties",
    default: "Default",
  };
  const own = Object.entries(labels)
    .filter(([key]) => s[key] !== undefined)
    .map(([key, label]) => label + " " + JSON.stringify(s[key]))
    .join(" · ");
  const variants = s.anyOf?.map(constraints).filter(Boolean) ?? [];
  return [own, variants.join(" or ")].filter(Boolean).join(" · ");
}
