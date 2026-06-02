// Model selection dropdown for the composer.
import * as DropdownMenu from "@radix-ui/react-dropdown-menu";
import { ChevronDown, LoaderCircle } from "lucide-react";
import { cn } from "@/lib/utils";
import { MODELS } from "@/lib/research-ide-constants";
import { RI_UI } from "./ui";

export function ModelPicker({
  model, onSelect,
}: {
  model: typeof MODELS[number];
  onSelect: (m: typeof MODELS[number]) => void;
}) {
  return (
    <DropdownMenu.Root>
      <DropdownMenu.Trigger asChild>
        <button className="flex items-center gap-1.5 rounded-[8px] bg-neutral-100/80 px-2.5 py-1.5 text-sm font-medium text-neutral-800 hover:bg-neutral-200/70 transition-colors outline-none">
          <LoaderCircle className="h-3.5 w-3.5 text-neutral-500" />
          {model.label}
          <ChevronDown className="h-3 w-3 text-neutral-400" />
        </button>
      </DropdownMenu.Trigger>
      <DropdownMenu.Portal>
        <DropdownMenu.Content align="start" sideOffset={6}
          className={`${RI_UI.menu} w-[220px]`}>
          {MODELS.map(m => (
            <DropdownMenu.Item key={m.id} onSelect={() => onSelect(m)}
              className={cn(
                "flex min-h-11 cursor-pointer flex-col justify-center gap-0.5 rounded-[8px] px-2.5 py-1.5 outline-none transition-colors data-[highlighted]:bg-neutral-200/60",
                m.id === model.id && "bg-neutral-100",
              )}>
              <span className={cn(RI_UI.menuRowText, m.id === model.id ? "text-neutral-950" : "text-neutral-800")}>
                {m.label}
              </span>
              <span className={RI_UI.menuRowSubtext}>{m.desc}</span>
            </DropdownMenu.Item>
          ))}
        </DropdownMenu.Content>
      </DropdownMenu.Portal>
    </DropdownMenu.Root>
  );
}
