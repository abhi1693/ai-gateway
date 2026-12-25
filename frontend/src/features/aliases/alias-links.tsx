import { Link } from "@/ui/atoms";

export function AliasLinks({ names }: { names: string[] }) {
  return names.length ? (
    <span className="alias-links">
      {names.map((name) => (
        <Link key={name} href={"/aliases/" + name}>
          {name}
        </Link>
      ))}
    </span>
  ) : (
    <>—</>
  );
}
