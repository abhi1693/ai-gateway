import React, { useRef } from "react";
import useIsBrowser from "@docusaurus/useIsBrowser";

export default function ChoiceMenu({ id, label, value, options, onChange }) {
  const ready = useIsBrowser();
  const trigger = useRef(null);
  const menu = useRef(null);

  function openMenu() {
    menu.current.showPopover({ source: trigger.current });
    menu.current.children[options.indexOf(value)].focus();
  }

  function move(event) {
    const items = Array.from(menu.current.children);
    const index = items.indexOf(event.target);
    const next = {
      ArrowDown: (index + 1) % items.length,
      ArrowUp: (index + items.length - 1) % items.length,
      Home: 0,
      End: items.length - 1,
    }[event.key];
    if (next !== undefined) {
      event.preventDefault();
      items[next].focus();
    }
  }

  return (
    <>
      <button
        type="button"
        className="api-choice"
        disabled={!ready}
        ref={trigger}
        popoverTarget={id}
        aria-haspopup="menu"
        aria-label={label + ": " + value}
        style={{ anchorName: "--" + id }}
        onClick={(event) => {
          // Move focus immediately so rapid keystrokes reach the menu.
          if (!menu.current.matches(":popover-open")) {
            event.preventDefault();
            openMenu();
          }
        }}
        onKeyDown={(event) => {
          if (["ArrowDown", "ArrowUp"].includes(event.key)) {
            event.preventDefault();
            openMenu();
          }
        }}
      >
        {value}
      </button>
      <div
        role="menu"
        tabIndex={-1}
        aria-label={label}
        className="api-options"
        id={id}
        ref={menu}
        popover="auto"
        style={{ positionAnchor: "--" + id }}
        onBlur={(event) => {
          if (
            event.relatedTarget &&
            !event.currentTarget.contains(event.relatedTarget) &&
            event.relatedTarget !== trigger.current
          )
            event.currentTarget.hidePopover();
        }}
        onKeyDown={move}
      >
        {options.map((option) => (
          <button
            type="button"
            key={option}
            role="menuitemradio"
            aria-checked={option === value}
            tabIndex={-1}
            onClick={() => {
              menu.current.hidePopover();
              trigger.current.focus({ preventScroll: true });
              onChange(option);
            }}
          >
            {option}
          </button>
        ))}
      </div>
    </>
  );
}
