import { SignIn } from "@clerk/nextjs";

export default function LoginPage() {
  return (
    <div className="flex min-h-full items-center justify-center px-4 py-16">
      <SignIn routing="hash" forceRedirectUrl="/dashboard" />
    </div>
  );
}
