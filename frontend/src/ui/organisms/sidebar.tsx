import { X, type LucideIcon } from "lucide-react";
import { Icon, Link } from "../atoms";
import { IconButton } from "../molecules";

export type Destination = readonly [
  name: string,
  url: string,
  icon: LucideIcon,
  group: string,
];
export type SidebarProps = {
  links: readonly Destination[];
  current: string;
  /** The level these links belong to. */
  label: string;
};

export function Sidebar({
  links,
  current,
  label,
  close,
}: SidebarProps & { close?: () => void }) {
  return (
    <div className="rail">
      {close && (
        <div className="rail-heading">
          <strong>Menu</strong>
          <IconButton
            variant="quiet"
            label="Close menu"
            icon={X}
            onClick={close}
          />
        </div>
      )}
      <nav aria-label={label}>
        {Object.entries(Object.groupBy(links, (link) => link[3])).map(
          ([group, items]) => (
            <div key={group} role="group" aria-label={group}>
              <span className="rail-label" aria-hidden>
                {group}
              </span>
              {items?.map(([name, url, glyph]) => (
                <Link
                  key={url}
                  href={url}
                  onClick={close}
                  aria-current={current === name ? "page" : undefined}
                >
                  <Icon icon={glyph} />
                  {name}
                </Link>
              ))}
            </div>
          ),
        )}
      </nav>
    </div>
  );
}
