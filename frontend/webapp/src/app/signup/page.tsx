import { SignUp } from "@clerk/nextjs";

export default function SignupPage() {
  return (
    <div className="flex min-h-full items-center justify-center px-4 py-16">
      <SignUp routing="hash" forceRedirectUrl="/onboarding" />
    </div>
  );
}
