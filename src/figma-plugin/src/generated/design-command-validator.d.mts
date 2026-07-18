type ValidationError = {
  instancePath: string;
  message?: string;
};

declare const validate: ((input: unknown) => boolean) & {
  errors?: ValidationError[] | null;
};

export default validate;