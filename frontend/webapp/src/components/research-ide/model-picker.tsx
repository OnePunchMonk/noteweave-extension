// Model selection dropdown for the composer.
import * as DropdownMenu from "@radix-ui/react-dropdown-menu";
import { ChevronDown, Sparkles } from "lucide-react";
import { cn } from "@/lib/utils";
import { MODELS } from "@/lib/research-ide-constants";

export function ModelPicker({
  model, onSelect,
}: {
  model: typeof MODELS[number];
  onSelect: (m: typeof MODELS[number]) => void;
}) {
  return (
    <DropdownMenu.Root>
      <DropdownMenu.Trigger asChild>
        <button className="flex items-center gap-1.5 rounded-lg px-2 py-1.5 text-[13px] text-neutral-600 hover:bg-neutral-100 transition-colors outline-none">
          <Sparkles className="h-3.5 w-3.5 text-[#B75D57]" />
          {model.label}
          <ChevronDown className="h-3 w-3 text-neutral-400" />
        </button>
      </DropdownMenu.Trigger>
      <DropdownMenu.Portal>
        <DropdownMenu.Content align="start" sideOffset={6}
          className="z-50 w-[240px] rounded-xl border border-neutral-200 bg-white p-1 shadow-lg">
          {MODELS.map(m => (
            <DropdownMenu.Item key={m.id} onSelect={() => onSelect(m)}
              className={cn(
                "flex cursor-pointer flex-col gap-0.5 rounded-md px-2.5 py-2 outline-none data-[highlighted]:bg-[#FBF0EF]",
                m.id === model.id && "bg-[#FBF0EF]",
              )}>
              <span className={cn("text-[13px] font-medium", m.id === model.id ? "text-[#B75D57]" : "text-neutral-800")}>
                {m.label}
              </span>
              <span className="text-[11px] text-neutral-400">{m.desc}</span>
            </DropdownMenu.Item>
          ))}
        </DropdownMenu.Content>
      </DropdownMenu.Portal>
    </DropdownMenu.Root>
  );
}
