import type { ButtonHTMLAttributes } from "react";

type ButtonVariant = "primary" | "secondary" | "danger" | "ghost";

const VARIANT_CLASSES: Record<ButtonVariant, string> = {
  primary:
    "border-[#F4F4F5] bg-[#F4F4F5] text-[#09090B] hover:bg-[#E4E4E7] disabled:bg-[#27272A] disabled:border-[#27272A] disabled:text-[#71717A]",
  secondary:
    "border-[#26262C] bg-[#18181C] text-[#F4F4F5] hover:border-[#3F3F46] hover:bg-[#222227] disabled:text-[#71717A]",
  danger:
    "border-[#EF4444]/40 bg-[#EF4444]/10 text-[#FCA5A5] hover:bg-[#EF4444]/20 disabled:opacity-50",
  ghost:
    "border-transparent bg-transparent text-[#9CA3AF] hover:bg-[#18181C] hover:text-[#F4F4F5] disabled:opacity-50",
};

interface ButtonProps extends ButtonHTMLAttributes<HTMLButtonElement> {
  variant?: ButtonVariant;
}

export function Button({
  variant = "secondary",
  className = "",
  type = "button",
  ...props
}: ButtonProps) {
  return (
    <button
      type={type}
      className={`inline-flex items-center justify-center gap-1.5 rounded-md border px-3 py-1.5 text-xs font-medium transition-colors cursor-pointer disabled:cursor-not-allowed ${VARIANT_CLASSES[variant]} ${className}`}
      {...props}
    />
  );
}
